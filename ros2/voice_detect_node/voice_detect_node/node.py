"""ROS node owning the Windows capture/inference worker process."""
import json
import math
import subprocess
import threading
import time

TOPIC = "/project_a/speaker/identity"
RECOGNITION_TOPIC = "/project_a/speaker/recognition"
DIRECTION_TOPIC = "/project_a/speaker/direction"


class FeatureMailbox:
    def __init__(self):
        self.latest = None
        self.last_recognized = None
        self.lock = threading.Lock()

    def update(self, data):
        timestamp = data.get("timestamp")
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError("Invalid feature timestamp")
        if data.get("source") != "voice_detect":
            raise ValueError("Invalid feature source")
        recognition = dict(data["recognition"])
        direction = dict(data["direction"])
        status = recognition.get("status")
        if status not in ("recognized", "unknown", "pending", "insufficient_speech", "unusable_audio",
                          "disabled", "error"):
            raise ValueError("Invalid recognition status")
        if direction.get("status") not in ("ok", "ambiguous", "no_signal", "disabled", "error"):
            raise ValueError("Invalid direction status")
        user_id = recognition.get("user_id")
        if not isinstance(user_id, str) or len(user_id) > 64:
            raise ValueError("Invalid recognition user_id")
        if status == "recognized":
            if not user_id or user_id != user_id.strip() or user_id == "UNKNOWN":
                raise ValueError("Recognized speakers must have a valid user ID")
        else:
            recognition["user_id"] = ""
        location = direction.get("work_area", "")
        if location == "C":  # Older workers labeled their right-side area C.
            location = "A"
        if location not in ("", "A", "B"):
            raise ValueError("Invalid work area")
        speech_turn = data.get("speech_turn_start_sample")
        if speech_turn is not None and (type(speech_turn) is not int or speech_turn < 0):
            raise ValueError("Invalid speech turn")
        if direction["status"] != "ok":
            direction["azimuth_deg"] = None
        if direction["status"] in ("disabled", "error") or ("speech_turn_start_sample" in data and speech_turn is None):
            location = ""
        direction["work_area"] = location
        value = dict(timestamp=timestamp, source="voice_detect",
                     recognition=recognition, direction=direction)
        with self.lock:
            if self.latest is not None and timestamp < self.latest["timestamp"]:
                return False
            identity = self.latest["identity"].copy() if self.latest else dict(user_id="", location="")
            if status == "recognized":
                identity["user_id"] = user_id
                self.last_recognized = user_id, timestamp
            elif status == "insufficient_speech" and self.last_recognized is not None:
                confirmed_id, confirmed_at = self.last_recognized
                recognition.update(status="held", user_id=confirmed_id, last_recognized_at=confirmed_at)
            else:
                self.last_recognized = None
            if status == "disabled":
                identity["user_id"] = ""
            if direction["status"] == "disabled":
                identity["location"] = ""
            elif direction["status"] == "ok" and location:
                identity["location"] = location
            value["identity"] = identity
            self.latest = value
            return True

    def snapshot(self, now):
        with self.lock:
            if self.latest is None or not 0 <= now - self.latest["timestamp"] <= 3:
                return None
            return json.loads(json.dumps(self.latest))

    def messages(self, now):
        """Publish the confirmed identity while keeping diagnostic observations time-bounded."""
        with self.lock:
            if self.latest is None:
                return {TOPIC: identity_message({}, now)}
            if now < self.latest["timestamp"]:
                return {}
            if now - self.latest["timestamp"] <= 3:
                return topic_messages(self.latest, publish_at=now)
            return {TOPIC: identity_message(self.latest["identity"], now, self.latest["source"])}


def identity_message(identity, timestamp, source="voice_detect"):
    return dict(user_id=identity.get("user_id") or "none", location=identity.get("location") or "none",
                timestamp=timestamp, source=source)


def topic_messages(features, *, publish_at=None):
    """Build diagnostics from the observation and identity from confirmed values."""
    recognition = features["recognition"]
    direction = features["direction"]
    timestamp, source = features["timestamp"], features["source"]
    status = recognition["status"]
    recognition_time = recognition["last_recognized_at"] if status == "held" else timestamp
    location = direction["work_area"]
    identity = features.get("identity", dict(user_id=recognition["user_id"] if status == "recognized" else "",
                                             location=location))
    return {
        TOPIC: identity_message(identity, timestamp if publish_at is None else publish_at, source),
        RECOGNITION_TOPIC: dict(recognition, timestamp=recognition_time, source=source),
        DIRECTION_TOPIC: dict(status=direction["status"], location=location,
                              timestamp=timestamp, source=source),
    }


def main(args=None):
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from rclpy.node import Node
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    from std_msgs.msg import String

    class SpeakerIdentityNode(Node):
        def __init__(self):
            super().__init__("speaker_identity")
            self.features = FeatureMailbox()
            self.failure = None
            self.worker_complete = False
            self.process = None
            command = self.declare_parameter("worker_command", [""]).value
            self.workbench_preview = self.declare_parameter("workbench_preview", False).value
            if not command or any(not isinstance(arg, str) or not arg for arg in command):
                raise ValueError("Set worker_command to the Windows Python executable and voice_app.py live arguments")
            active_names = self.get_node_names()
            if active_names.count("speaker_identity") > 1 or "mock_speaker_identity" in active_names:
                raise RuntimeError("Stop the other speaker identity producer before starting this node")
            qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE,
                             durability=DurabilityPolicy.VOLATILE)
            self.publishers_by_topic = {topic: self.create_publisher(String, topic, qos)
                                        for topic in (TOPIC, RECOGNITION_TOPIC, DIRECTION_TOPIC)}
            try:
                self.process = subprocess.Popen(list(command), stdout=subprocess.PIPE,
                                                text=True, encoding="utf8", errors="strict", bufsize=1)
                self.reader = threading.Thread(target=self.read_worker, daemon=True)
                self.reader.start()
                self.timer = self.create_timer(.5, self.publish_latest)
            except BaseException:
                self.close()
                raise

        def read_worker(self):
            try:
                for line in self.process.stdout:
                    event = json.loads(line)
                    if event.get("kind") == "features":
                        self.features.update(event["data"])
                    elif event.get("kind") == "error":
                        raise RuntimeError(event.get("error", "Worker failed"))
                    elif event.get("kind") == "status":
                        message = event.get("message")
                        self.get_logger().info("Capture worker: " + (message or event["phase"]))
                        if self.workbench_preview and message and event["phase"] == "level_reference_applied":
                            print("VOICE_DETECT_STATUS " + message, flush=True)
                    elif event.get("kind") == "complete":
                        self.worker_complete = True
                        return
                self.failure = "Capture worker exited"
            except Exception as error:
                self.failure = str(error)

        def publish_latest(self):
            if self.failure:
                self.get_logger().error(self.failure)
                rclpy.try_shutdown()
                return
            messages = self.features.messages(time.time())
            if messages:
                for topic, payload in messages.items():
                    self.publishers_by_topic[topic].publish(
                        String(data=json.dumps(payload, ensure_ascii=False, allow_nan=False)))
                if self.workbench_preview:
                    print("VOICE_DETECT_TOPICS " + json.dumps(messages, ensure_ascii=False, allow_nan=False),
                          flush=True)
            if self.worker_complete:
                rclpy.try_shutdown()

        def close(self):
            if self.process is not None:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait()
                if self.process.stdout:
                    self.process.stdout.close()
                if hasattr(self, "reader") and self.reader.is_alive():
                    self.reader.join(timeout=2)
            self.destroy_node()

    rclpy.init(args=args)
    node = None
    failed = False
    try:
        node = SpeakerIdentityNode()
        rclpy.spin(node)
        failed = bool(node.failure)
    except (KeyboardInterrupt, ExternalShutdownException):
        failed = bool(node and node.failure)
    finally:
        if node is not None:
            node.close()
        rclpy.try_shutdown()
    if failed:
        raise SystemExit(1)
