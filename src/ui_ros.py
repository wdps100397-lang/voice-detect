"""Run the ROS publisher or preview its topic payloads in the workbench."""
import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
import time

import numpy as np

from ros2.voice_detect_node.voice_detect_node.node import FeatureMailbox, topic_messages
from src.common import ROOT, load_tracks, read_json
from src.work_areas import WorkAreaTracker


def preview_session(display):
    mailbox = FeatureMailbox()

    def emit(event):
        if event["kind"] != "features":
            return
        data = event["data"]
        mailbox.update(data)
        snapshot = mailbox.snapshot(time.time())
        if snapshot is not None:
            display(topic_messages(snapshot), data["direction"]["azimuth_deg"])

    return emit


def mock_events(stop, emit):
    tracker = WorkAreaTracker(.5)
    started = time.time()
    # The first speaker's raw angle moves from left to right within one utterance.
    angles = (90, 88, 92, -75, -82, -90, None, 0, 4, -2, None)
    for index, angle in enumerate(angles):
        if index:
            time.sleep(.5)
        if stop():
            return
        timestamp = started + index * .5
        turn = 0 if index < 6 else 56000 if 7 <= index <= 9 else None
        if index in (6, 10):
            tracker.clear()
        direction = dict(status="no_signal" if angle is None else "ok", azimuth_deg=angle)
        direction["work_area"] = tracker.update(direction, timestamp)
        emit(dict(kind="features", data=dict(
            timestamp=timestamp, source="voice_detect", speech_turn_start_sample=turn,
            recognition=dict(status="recognized" if turn is not None else "insufficient_speech",
                             user_id="demo_left" if turn == 0 else "demo_front" if turn else ""),
            direction=direction)))


def replay_events(config, geometry, tracks, stop, emit):
    from src.live import run_live_config

    rate = config["sample_rate_hz"]
    length = min(map(len, tracks))
    if length < rate * config["window_seconds"]:
        raise ValueError("錄音比分析音窗短。請使用至少 1.5 秒的錄音。")
    tail = round(rate * (config["speech_gap_seconds"] + .5))
    audio = [np.pad(track[:length], (0, tail)) for track in tracks]
    last = length + tail
    step = round(rate * config["update_seconds"])

    class Playback:
        def __enter__(self):
            # Advance every analysis window even when inference misses a wall-clock tick.
            self.end_sample = round(rate * config["window_seconds"]) - step
            self.started_at = time.time()
            return self

        def snapshots(self):
            self.end_sample = min(last, self.end_sample + step)
            return [(0, track[:self.end_sample]) for track in audio]

        def __exit__(self, *_):
            pass

    playback = Playback()
    run_live_config(config, emit,
                    lambda: stop() or playback.end_sample >= last,
                    geometry=geometry, track_speech_turn=True, capture_factory=lambda *args, **kwargs: playback)


def run_test_worker(config, emit):
    def stop():
        return False

    if config["ros_test_source"] == "mock":
        mock_events(stop, emit)
    elif config["ros_test_source"] == "wav":
        rate, tracks = load_tracks(config["ros_test_tracks"])
        config["sample_rate_hz"] = rate
        replay_events(config, read_json(config["array_config"]), tracks, stop, emit)
    else:
        raise ValueError("Invalid ROS 2 test source")
    emit(dict(kind="complete"))


def run_node(config_file, domain, stop, display, report):
    if stop():
        return
    command = ["wsl.exe", "--cd", str(ROOT), "--exec", "bash",
               "scripts/run_speaker_node_ui.sh", str(Path(config_file)), str(domain)]
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    except FileNotFoundError as error:
        raise ValueError("找不到 WSL。仍可使用假資料或 WAV 回放。") from error

    output = Queue()

    def read():
        for line in process.stdout:
            output.put(line.strip())
        output.put(None)

    reader = Thread(target=read, daemon=True)
    reader.start()
    last = ""
    failure = ""
    try:
        while not stop():
            try:
                line = output.get(timeout=.2)
            except Empty:
                continue
            if line is None:
                if process.wait() != 0:
                    raise ValueError(failure or last or "ROS 2 node 無法啟動")
                return
            if line.startswith("VOICE_DETECT_TOPICS "):
                display(json.loads(line.removeprefix("VOICE_DETECT_TOPICS ")), None)
                report("ROS 2 正在發布 topic")
            elif line.startswith("VOICE_DETECT_STATUS "):
                last = line.removeprefix("VOICE_DETECT_STATUS ")
                report(last)
            elif line:
                last = line
                if "[ERROR]" in line or line.lower().startswith("error:"):
                    failure = line
    finally:
        try:
            # Closing stdin signals the WSL supervisor to stop the child process group.
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        reader.join(timeout=2)
        process.stdout.close()
