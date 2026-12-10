"""Continuous Windows acquisition and real speaker/azimuth observations."""
from collections import deque
from contextlib import ExitStack
from math import gcd
from pathlib import Path
import threading
import time

import numpy as np
import sounddevice as sd
from scipy.io import wavfile
from scipy.signal import resample_poly
import tempfile

from src.common import ROOT, read_json
from src.audio_transport import input_stream, timing_row, wasapi_inputs
from src.localization import (align_tracks, array_measurement_origin, calibration_distances, fit_clock,
                              in_robot_frame, measured_positions, robot_frame, validated_packet_clock)
from src.features import switches, evaluate, combined_identity
from src.work_areas import WorkAreaTracker

MIN_WINDOW_SECONDS = 1.0
DEFAULT_WINDOW_SECONDS = 1.5
DEFAULT_SPEECH_GAP_SECONDS = .8
DEFAULT_VAD_MODE = 1


class AudioRing:
    def __init__(self, capacity):
        self.capacity = capacity
        self.blocks = deque()
        self.total = 0
        self.size = 0
        self.lock = threading.Lock()
        self.error = None
        self.timings = deque(maxlen=8192)

    def append(self, data, status=None, timing=None):
        block = np.frombuffer(data, dtype="<i2").astype(np.float64) / 32768
        with self.lock:
            if status:
                self.error = str(status)
            if timing is not None:
                self.timings.append(timing_row(timing, self.total, len(block)))
            self.blocks.append(block)
            self.total += len(block)
            self.size += len(block)
            while self.size > self.capacity:
                excess = self.size - self.capacity
                first = self.blocks.popleft()
                if len(first) > excess:
                    self.blocks.appendleft(first[excess:])
                    self.size -= excess
                else:
                    self.size -= len(first)

    def snapshot(self):
        with self.lock:
            if self.error:
                raise RuntimeError(f"Audio discontinuity: {self.error}. Restart to recalibrate.")
            return self.total - self.size, np.concatenate(self.blocks) if self.blocks else np.array([])


class LiveCapture:
    def __init__(self, devices, rate, buffer_seconds, *, capture_mode="exclusive", latency_seconds=None):
        if len(devices) not in (1, 3, 4) or len(set(devices)) != len(devices) or any(isinstance(device, bool) or not isinstance(device, int) or device < 0 for device in devices):
            raise ValueError("Select distinct WASAPI devices in physical A/B/C/D order")
        self.devices = devices
        self.rate = rate
        self.rings = [AudioRing(round(rate * buffer_seconds)) for _ in devices]
        self.stack = ExitStack()
        self.streams = []
        self.started_at = None
        self.capture_mode = capture_mode
        self.latency_seconds = latency_seconds

    def __enter__(self):
        try:
            for device, ring in zip(self.devices, self.rings):
                info = sd.query_devices(device, "input")
                if sd.query_hostapis(info["hostapi"])["name"] != "Windows WASAPI":
                    raise ValueError("Live USB acquisition requires WASAPI inputs")
                def callback(data, frames, timing, status, target=ring):
                    target.append(data, status, timing)
                stream = input_stream(device, self.rate, callback, mode=self.capture_mode,
                                      latency=self.latency_seconds)
                self.stack.callback(stream.close)
                self.streams.append(stream)
            self.started_at = time.time()
            for stream in self.streams:
                stream.start()
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def snapshots(self):
        if not all(stream.active for stream in self.streams):
            errors = [str(stream.error) for stream in self.streams if getattr(stream, "error", None)]
            raise RuntimeError("A microphone stopped. Restart the worker to recalibrate. " + " ".join(errors))
        return [ring.snapshot() for ring in self.rings]


def aligned_window(snapshots, clock, rate, seconds, *, positions=None, packet_samples=0):
    if len(snapshots) != len(clock["channels"]):
        raise ValueError("Clock channel count differs from the active microphones")
    # Reserve enough samples for either sign of device offset, then interpolate
    # each device onto A's sample-time axis.
    common_end = min((start + len(audio)) / rate for start, audio in snapshots)
    allowance = max(abs(row["offset_seconds"]) + abs(row["drift"]) * common_end
                    for row in clock["channels"]) + .02
    # Packet correlation needs future context around the last 100 ms frame.
    end = common_end - allowance - (.15 if packet_samples else 0)
    if packet_samples:
        try:
            audio, _ = align_tracks([audio for _, audio in snapshots], rate, clock, end - seconds, end,
                                    starts=[start for start, _ in snapshots], positions=positions,
                                    packet_samples=packet_samples, live_window=True)
        except ValueError:
            return None
        return end, audio
    times = np.arange(round((end - seconds) * rate), round(end * rate)) / rate
    if len(times) == 0:
        return None
    aligned = []
    for (start, audio), channel in zip(snapshots, clock["channels"]):
        indices = (times + channel["offset_seconds"] + channel["drift"] * times) * rate - start
        if not len(audio) or indices.min() < 0 or indices.max() >= len(audio) - 1:
            return None
        aligned.append(np.interp(indices, np.arange(len(audio)), audio))
    return end, aligned


class SpeechTurn:
    """Track one utterance using new frames from the capture stream."""

    frame_seconds = .03

    def __init__(self, speech_gap_seconds, vad_mode):
        if not .2 <= speech_gap_seconds <= 5:
            raise ValueError("speech_gap_seconds must be between 0.2 and 5")
        if type(vad_mode) is not int or not 0 <= vad_mode <= 3:
            raise ValueError("vad_mode must be an integer from 0 to 3")
        self.speech_gap_seconds = speech_gap_seconds
        self.next_sample = None
        self.turn_start = None
        self.last_voice_end = None
        self.previous_voice_end = None
        self.vad_mode = vad_mode
        from webrtcvad import Vad
        self.vad = Vad(vad_mode)

    @staticmethod
    def vad_pcm(block, rate):
        if rate not in (16000, 32000, 48000):
            divisor = gcd(rate, 16000)
            converted = resample_poly(block, 16000 // divisor, rate // divisor, axis=-1)
            size = min(converted.shape[-1], 480)
            block = np.zeros((*converted.shape[:-1], 480))
            block[..., :size] = converted[..., :size]
            rate = 16000
        pcm = (np.clip(block, -1, .999969) * 32768).astype("<i2")
        return pcm, rate

    def has_speech(self, block, rate):
        pcm, rate = self.vad_pcm(block, rate)
        return self.vad.is_speech(pcm.tobytes(), rate)

    def reset_turn(self):
        if self.last_voice_end is not None:
            self.previous_voice_end = self.last_voice_end
        self.turn_start = self.last_voice_end = None

    def on_voiced_frame(self, block):
        pass

    def advance(self, audio, rate, end_sample, *, history=None):
        window_start = end_sample - audio.shape[-1]
        buffered = history if history is not None else audio
        start = end_sample - buffered.shape[-1]
        frame_size = round(rate * self.frame_seconds)
        gap = round(rate * self.speech_gap_seconds)
        if self.next_sample is None:
            self.next_sample = max(start, window_start)
        elif self.next_sample < start:
            self.next_sample = start
            self.reset_turn()
        for begin in range(self.next_sample, end_sample - frame_size + 1, frame_size):
            finish = begin + frame_size
            self.next_sample = finish
            block = buffered[..., begin - start:finish - start]
            if self.has_speech(block, rate):
                if self.turn_start is None:
                    self.turn_start = begin
                self.last_voice_end = finish
                self.on_voiced_frame(block)
            elif self.last_voice_end is not None and finish - self.last_voice_end >= gap:
                self.reset_turn()


class Recognizer(SpeechTurn):
    def __init__(self, database, threshold, margin, window_seconds, speech_gap_seconds, *,
                 vad_mode=DEFAULT_VAD_MODE, min_speech_seconds=None, fixed_a=False, preferred_inputs=None):
        if not np.isfinite([threshold, margin]).all() or not -1 <= threshold <= 1 or not 0 <= margin <= 2:
            raise ValueError("Invalid speaker threshold or margin")
        if not isinstance(fixed_a, bool):
            raise ValueError("speaker_fixed_a must be a JSON boolean")
        super().__init__(speech_gap_seconds, vad_mode)
        self.database = database
        self.threshold = threshold
        self.margin = margin
        self.preferred_inputs = preferred_inputs if preferred_inputs is not None else ((0,) if fixed_a else None)
        self.min_speech_seconds = (min(2.0, round(window_seconds * .8, 3))
                                   if min_speech_seconds is None else float(min_speech_seconds))
        if not .3 <= self.min_speech_seconds <= 3:
            raise ValueError("speaker_min_speech_seconds must be between 0.3 and 3")
        # Keep up to three seconds of voiced frames for the current turn.
        self.voiced_frames = deque(maxlen=100)
        self.turn_result = None
        self.input_vads = None
        self.input_frames = []
        self.noise_power = None
        from src.speakers import SpeakerEngine
        self.engine = SpeakerEngine()
        if not self.engine.database(database)["speakers"]:
            raise ValueError("Enroll Project A user IDs before starting the live node")

    def identify(self, audio, rate):
        # Reuse the exact enrollment/verification preprocessing and model.
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "window.wav"
            wavfile.write(file, rate, audio.astype("float32"))
            return self.engine.identify(file, self.database, self.threshold, self.margin,
                                        min_speech_seconds=self.min_speech_seconds)

    def reset_turn(self):
        super().reset_turn()
        self.turn_result = None
        self.voiced_frames.clear()
        for frames in self.input_frames:
            frames.clear()

    def has_speech(self, block, rate):
        if block.ndim == 1:
            return super().has_speech(block, rate)
        pcm, vad_rate = self.vad_pcm(block, rate)
        power = np.var(block, axis=-1)
        self.voice_quality = power / self.noise_power
        self.voiced_inputs = [
            i for i, (vad, track) in enumerate(zip(self.input_vads, pcm))
            if vad.is_speech(track.tobytes(), vad_rate)
            and self.voice_quality[i] >= 2.5 and power[i] >= 10 ** (-65 / 10)
            and np.max(np.abs(block[i])) < .999
        ]
        return bool(self.voiced_inputs)

    def on_voiced_frame(self, block):
        if self.turn_result is not None and self.turn_result["status"] == "recognized":
            return
        if block.ndim == 1:
            self.voiced_frames.append(block.copy())
        else:
            for index in self.voiced_inputs:
                self.input_frames[index].append((block[index].copy(), self.voice_quality[index]))
        self.turn_result = None

    def update_noise_floor(self, audio, frame_size):
        if self.input_vads is None:
            from webrtcvad import Vad
            self.input_vads = [Vad(self.vad_mode) for _ in audio]
            self.input_frames = [deque(maxlen=100) for _ in audio]
            self.noise_power = np.full(len(audio), 1e-10)
        samples = audio.shape[-1] // frame_size * frame_size
        if samples >= frame_size * 5:
            power = np.var(audio[:, -samples:].reshape(len(audio), -1, frame_size), axis=-1)
            floor = np.maximum(np.percentile(power, 20, axis=1), 1e-10)
            # Keep the pre-speech noise floor when an utterance fills the rolling window.
            self.noise_power = floor if self.turn_start is None else np.minimum(self.noise_power, floor)

    def identify_inputs(self, rate, offset, frame_size):
        if self.turn_result is not None:
            return self.turn_result, offset
        indices = range(len(self.input_frames)) if self.preferred_inputs is None else self.preferred_inputs
        candidates = [(i, self.input_frames[i]) for i in indices if self.input_frames[i]]
        if self.preferred_inputs is None:
            candidates.sort(key=lambda row: (len(row[1]) * frame_size / rate >= self.min_speech_seconds,
                                             float(np.median([quality for _, quality in row[1]])), len(row[1])),
                            reverse=True)
        best = None
        for index, frames in candidates:
            detected = round(len(frames) * frame_size / rate, 3)
            details = dict(microphone="ABCD"[index], detected_speech_seconds=detected)
            if detected < self.min_speech_seconds:
                if best is None:
                    best = dict(status="pending", user_id="", required_speech_seconds=self.min_speech_seconds, **details)
                continue
            audio = np.concatenate([frame for frame, _ in frames])
            result = dict(self.engine.identify_speech(audio, rate, self.database, self.threshold, self.margin), **details)
            if result["status"] == "recognized":
                best = result
                break
            if best is None or best["status"] == "pending":
                best = result
        self.turn_result = best or dict(status="insufficient_speech", user_id="", detected_speech_seconds=0.)
        return self.turn_result, offset

    def identify_window(self, audio, rate, end_sample, *, history=None):
        """Accumulate new voiced frames until a pause ends the turn."""
        frame_size = round(rate * self.frame_seconds)
        if audio.ndim == 2:
            self.update_noise_floor(audio, frame_size)
        self.advance(audio, rate, end_sample, history=history)
        if self.turn_start is None:
            result, offset = dict(status="insufficient_speech", user_id="", detected_speech_seconds=0.), 0
        else:
            result, offset = self.identify_turn(audio, rate, end_sample, frame_size)
        if self.preferred_inputs and len(self.preferred_inputs) == 1:
            result = dict(result, microphone="ABCD"[self.preferred_inputs[0]])
        return result, offset

    def identify_turn(self, audio, rate, end_sample, frame_size):
        offset = max(0, self.turn_start - (end_sample - audio.shape[-1]))
        if audio.ndim == 2:
            return self.identify_inputs(rate, offset, frame_size)
        detected = round(len(self.voiced_frames) * frame_size / rate, 3)
        if detected < self.min_speech_seconds:
            return dict(status="pending", user_id="", detected_speech_seconds=detected,
                        required_speech_seconds=self.min_speech_seconds), offset
        if self.turn_result is None:
            result = self.engine.identify_speech(np.concatenate(self.voiced_frames), rate,
                                                 self.database, self.threshold, self.margin)
            self.turn_result = dict(result, detected_speech_seconds=detected)
        return self.turn_result, offset


def observation(audio, rate, positions, recognizer, timestamp, now,
                enable_speaker=True, enable_localization=True,
                speaker_error=None, localization_error=None, window_end_sample=None, speaker_history=None,
                *, frame=None, level_locator=None, speech_turn=None, check_freshness=True):
    if check_freshness and not 0 <= now - timestamp <= 3:
        return None, dict(status="stale")
    speaker, location = evaluate(audio, rate, positions, recognizer,
                                 enable_speaker, enable_localization,
                                 speaker_error, localization_error, window_end_sample=window_end_sample,
                                 speaker_history=speaker_history, level_locator=level_locator,
                                 speech_turn=speech_turn)
    location = in_robot_frame(location, frame)
    if "detected_speech_seconds" in speaker and len(audio[0]):
        label = speaker.get("microphone", "A")
        index = "ABCD".index(label)
        track = speaker_history[index][-len(audio[0]):] if getattr(speaker_history, "ndim", 1) == 2 else audio[0]
        power = np.mean(np.square(track)) if len(track) else 0
        speaker = dict(speaker, input_rms_dbfs=round(10 * np.log10(max(power, 1e-12)), 1))
    if check_freshness and not 0 <= time.time() - timestamp <= 3:
        return None, dict(status="stale_after_inference")
    payload = combined_identity(speaker, location, timestamp)
    status = "partial"
    if payload is not None:
        status = "observed"
    elif speaker["status"] == "error" or location["status"] == "error":
        status = "degraded"
    elif speaker["status"] in ("pending", "insufficient_speech", "unusable_audio"):
        status = "insufficient_speech"
    return payload, dict(status=status, direction=location, recognition=speaker)


def raw_window(snapshots, rate, seconds, *, channels=1):
    inputs = snapshots[:channels]
    size = round(seconds * rate)
    end = min(start + len(audio) for start, audio in inputs)
    begin = end - size
    if any(begin < start for start, _ in inputs):
        return None
    return end / rate, [audio[begin - start:end - start] for start, audio in inputs]


def array_speaker_history(snapshots, first, end_sample):
    # Retain independent raw tracks. If a device is behind, its missing samples
    # contribute silence while the remaining microphones can still be recognized.
    history = np.zeros((len(snapshots), max(0, end_sample - first)))
    for row, (start, audio) in zip(history, snapshots):
        begin = max(first, start)
        end = min(end_sample, start + len(audio))
        if begin < end:
            row[begin - first:end - first] = audio[begin - start:end - start]
    return history


def run_live(config_path, emit, stop=None):
    config = read_json(config_path)
    if "ros_test_source" in config:
        from src.ui_ros import run_test_worker
        return run_test_worker(config, emit)
    if config.get("devices_from_ui_pairing"):
        try:
            saved = read_json(ROOT / "data" / "ui_settings.json")
        except FileNotFoundError:
            pass
        else:
            paired = saved.get("array", {})
            config["device_endpoints"] = paired.get("device_endpoints", [])
            config["level_reference_dbfs"] = paired.get("level_reference_dbfs")
    return run_live_config(config, emit, stop, track_speech_turn=True)


def run_live_config(config, emit, stop=None, *, geometry=None, track_speech_turn=False, capture_factory=None):
    enable_speaker, enable_localization = switches(config)
    count = config.get("microphone_count", 4)
    if isinstance(count, bool) or not isinstance(count, int) or count not in (3, 4):
        raise ValueError("microphone_count must be 3 or 4")
    interval = float(config.get("update_seconds", .5))
    if not np.isfinite(interval) or interval < .1:
        raise ValueError("update_seconds must be finite and at least 0.1")
    window = DEFAULT_WINDOW_SECONDS
    if enable_speaker or enable_localization:
        window = float(config.get("window_seconds", DEFAULT_WINDOW_SECONDS))
        if not MIN_WINDOW_SECONDS <= window <= 10:
            raise ValueError(f"window_seconds must be between {MIN_WINDOW_SECONDS:g} and 10")
    positions, recognizer, frame = None, None, None
    level_locator = None
    packet_samples = 0
    speaker_capture_count = 1
    speaker_error, localization_error = None, None
    if enable_localization:
        try:
            if geometry is None:
                geometry = read_json(ROOT / config["array_config"])
            measured = measured_positions(geometry, count)
            method = config.get("localization_method", "tdoa")
            use_array_origin = method in ("level", "speech_level") and array_measurement_origin(geometry) is not None
            frame = robot_frame(geometry, measured, use_array_origin=use_array_origin)
            if method in ("level", "speech_level"):
                from src.level_localization import LevelLocator
                rate = int(config.get("sample_rate_hz", 48000))
                reference_dbfs = config.get("level_reference_dbfs", geometry.get("level_reference_dbfs"))
                level_locator = LevelLocator(measured, rate, reference_dbfs,
                                            speech_only=method == "speech_level", use_array_origin=use_array_origin)
                if reference_dbfs is not None and track_speech_turn and capture_factory is None:
                    corrections = {label: round(-float(db), 2)
                                   for label, db in zip("ABCD", level_locator.gain)}
                    message = "已套用逐支同點校準 · " + "、".join(
                        f"{label} {db:+.2f} dB" for label, db in corrections.items())
                    emit(dict(kind="status", phase="level_reference_applied", message=message,
                              level_correction_db=corrections))
            elif method == "tdoa":
                distances = calibration_distances(geometry, measured, config.get("calibration_distances_m"))
                packet_samples = geometry.get("clock_jump_samples", 0)
            else:
                raise ValueError("localization_method must be tdoa, level, or speech_level")
            positions = measured
        except Exception as error:
            localization_error = str(error)
    if enable_speaker:
        try:
            speech_gap = float(config.get("speech_gap_seconds", DEFAULT_SPEECH_GAP_SECONDS))
            order = config.get("speaker_input_order")
            preferred_inputs = None
            if order is not None:
                labels = tuple("ABCD"[:count])
                if (not isinstance(order, list) or not order or any(label not in labels for label in order)
                        or len(set(order)) != len(order)):
                    raise ValueError("speaker_input_order must list distinct active microphone labels")
                preferred_inputs = tuple(labels.index(label) for label in order)
                speaker_capture_count = max(preferred_inputs) + 1
            saved_thresholds = {}
            if config.get("speaker_thresholds_from_ui", False):
                try:
                    saved_thresholds = read_json(ROOT / "data" / "ui_settings.json").get("speaker", {})
                except FileNotFoundError:
                    pass
            threshold = float(saved_thresholds.get("threshold", config.get("threshold", .65)))
            margin = float(saved_thresholds.get("margin", config.get("margin", .08)))
            recognizer = Recognizer(ROOT / config["database"], threshold, margin, window, speech_gap,
                                    vad_mode=config.get("vad_mode", DEFAULT_VAD_MODE),
                                    min_speech_seconds=config.get("speaker_min_speech_seconds"),
                                    fixed_a=config.get("speaker_fixed_a", False),
                                    preferred_inputs=preferred_inputs)
        except Exception as error:
            speaker_error = str(error)
    speech_turn = None
    if track_speech_turn and positions is not None:
        speech_turn = recognizer if recognizer is not None else SpeechTurn(
            float(config.get("speech_gap_seconds", DEFAULT_SPEECH_GAP_SECONDS)),
            config.get("vad_mode", DEFAULT_VAD_MODE))
    turn_metadata = {"speech_turn_start_sample": None} if track_speech_turn else {}
    idle_features = dict(
        recognition=dict(status="error" if enable_speaker else "disabled", user_id="",
                         reason=speaker_error),
        direction=dict(status="error" if enable_localization else "disabled", azimuth_deg=None, work_area="",
                       reason=localization_error))
    if positions is None and recognizer is None:
        emit(dict(kind="status", phase="degraded" if enable_speaker or enable_localization else "disabled"))
        while not (stop and stop()):
            emit(dict(kind="features", data=dict(timestamp=time.time(), source="voice_detect",
                                                 **turn_metadata, **idle_features)))
            time.sleep(interval)
        return
    rate = int(config.get("sample_rate_hz", 48000))
    needs_clock = positions is not None and level_locator is None
    duration = float(config.get("calibration_seconds", 8)) if needs_clock else 0
    max_age = float(config.get("max_clock_age_seconds", 0)) if needs_clock else 0
    if not np.isfinite([rate, duration, max_age]).all() or rate < 16000 or max_age < 0:
        raise ValueError("Invalid sample rate or clock age")
    if needs_clock and not 5 <= duration <= 30:
        raise ValueError("calibration_seconds must be between 5 and 30")
    required = count if positions is not None else speaker_capture_count
    endpoints = config.get("device_endpoints", [])[:required]
    devices = config.get("devices", [])[:required]
    if config.get("devices_from_ui_pairing"):
        if len(endpoints) != required or not all(endpoints):
            raise ValueError("請先在 UI 的聲源定位頁完成麥克風配對，再啟動 node。")
        devices = [None] * required
    if len(devices) < required:
        raise ValueError(f"Configure at least {required} devices in A/B/C/D order")
    replaying = capture_factory is not None
    if not replaying and any(endpoints):
        by_endpoint = {device["endpoint_id"]: device["index"] for device in wasapi_inputs()}
        for index, endpoint in enumerate(endpoints):
            if not endpoint:
                continue
            if endpoint.lower() not in by_endpoint:
                raise ValueError(f"麥克風 {'ABCD'[index]} 的配對裝置未連線，請在聲源定位頁重新配對。")
            devices[index] = by_endpoint[endpoint.lower()]
        if len(set(devices)) != required:
            raise ValueError("每個孔位需選用不同的麥克風")
    clock = None
    transport = {}
    if "capture_mode" in config:
        transport["capture_mode"] = config["capture_mode"]
    if "capture_latency_seconds" in config:
        transport["latency_seconds"] = config["capture_latency_seconds"]
    with (capture_factory or LiveCapture)(devices, rate, max(duration + 2, window + 3), **transport) as capture:
        if needs_clock:
            emit(dict(kind="status", phase="calibrating",
                      message="Keep the broadband calibration source stationary until phase=ready"))
            deadline = time.monotonic() + duration + 10
            while True:
                if stop and stop():
                    return
                snapshots = capture.snapshots()
                if min(start + len(audio) for start, audio in snapshots) >= round(duration * rate):
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError("Calibration audio did not arrive before timeout")
                time.sleep(.05)
            try:
                if any(start != 0 for start, _ in snapshots):
                    raise ValueError("Calibration audio buffer expired")
                tracks = [audio for _, audio in snapshots]
                if packet_samples and duration >= 7:
                    clock = validated_packet_clock(tracks, rate, duration, distances, positions, packet_samples)
                else:
                    clock = fit_clock(tracks, rate, .5, duration - .2, distances, packet_samples=packet_samples)
            except Exception as error:
                localization_error = str(error)
        emit(dict(kind="status", phase="ready" if clock is not None or level_locator is not None or recognizer is not None else "degraded",
                  clock=clock, speaker_error=speaker_error, localization_error=localization_error))
        last_phase = None
        work_areas = WorkAreaTracker(interval, left_right=track_speech_turn)
        previous_turn = None
        while not (stop and stop()):
            tick = time.monotonic()
            snapshots = capture.snapshots()
            window_localization_error = localization_error
            if level_locator is not None:
                result = raw_window(snapshots, rate, window, channels=required)
            elif clock and packet_samples:
                result = aligned_window(snapshots, clock, rate, window,
                                        positions=positions, packet_samples=packet_samples)
            else:
                result = aligned_window(snapshots, clock, rate, window) if clock else raw_window(snapshots, rate, window)
            if result is None and clock is not None:
                result = raw_window(snapshots, rate, window)
                window_localization_error = localization_error or "Aligned localization window is unavailable"
            if result is not None:
                end, audio = result
                if max_age and clock is not None and end > duration + max_age:
                    window_localization_error = "Clock calibration validity expired; restart to recalibrate"
                timestamp = capture.started_at + end
                end_sample = round(end * rate)
                start_a, audio_a = snapshots[0]
                # Recover unprocessed frames outside the direction window, excluding calibration.
                first = max(start_a, round(duration * rate))
                history = (array_speaker_history(snapshots, first, end_sample)
                           if recognizer is not None and len(snapshots) > 1
                           else audio_a[first - start_a:max(first, end_sample) - start_a])
                if speech_turn is not None and speech_turn is not recognizer:
                    speech_turn.advance(audio[0], rate, end_sample, history=history)
                payload, diagnostics = observation(
                    audio, rate, positions, recognizer, timestamp, time.time(),
                    enable_speaker, enable_localization, speaker_error, window_localization_error,
                    window_end_sample=end_sample, speaker_history=history, frame=frame, level_locator=level_locator,
                    speech_turn=speech_turn, check_freshness=not replaying)
                if not diagnostics["status"].startswith("stale"):
                    if replaying:
                        timestamp = time.time()
                    direction = diagnostics["direction"]
                    turn_start = speech_turn.turn_start if speech_turn is not None else None
                    if track_speech_turn:
                        turn_metadata["speech_turn_start_sample"] = turn_start
                        if turn_start != previous_turn:
                            work_areas.clear()
                            previous_turn = turn_start
                    direction["work_area"] = (work_areas.update(direction, end)
                                              if not track_speech_turn or turn_start is not None else "")
                    if payload is not None:
                        emit(dict(kind="identity", data=dict(payload, timestamp=timestamp,
                                                             location=direction["work_area"])))
                    emit(dict(kind="features", data=dict(
                        timestamp=timestamp, source="voice_detect",
                        recognition=diagnostics["recognition"], direction=direction, **turn_metadata)))
                if diagnostics["status"] != last_phase:
                    emit(dict(kind="status", phase=diagnostics["status"]))
                    last_phase = diagnostics["status"]
            time.sleep(max(0, interval - (time.monotonic() - tick)))
