import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.common import ROOT
from src.live import AudioRing, Recognizer, SpeechTurn, aligned_window, observation, run_live, run_live_config
from src.work_areas import WorkAreaTracker

spec = importlib.util.spec_from_file_location(
    "ros_speaker_node", ROOT / "ros2/voice_detect_node/voice_detect_node/node.py")
ros_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ros_module)


class LiveTests(unittest.TestCase):
    def test_ring_keeps_absolute_sample_positions(self):
        ring = AudioRing(5)
        ring.append(np.array([1, 2, 3], dtype="<i2").tobytes())
        ring.append(np.array([4, 5, 6, 7], dtype="<i2").tobytes())
        start, audio = ring.snapshot()
        self.assertEqual(start, 2)
        np.testing.assert_allclose(audio * 32768, [3, 4, 5, 6, 7])

    def test_discontinuity_invalidates_clock(self):
        ring = AudioRing(10)
        ring.append(np.zeros(3, dtype="<i2").tobytes(), "input overflow")
        with self.assertRaises(RuntimeError):
            ring.snapshot()

    def test_clock_corrected_live_window(self):
        rate = 16000
        times = np.arange(rate * 5) / rate
        source_times = np.arange(-rate, rate * 6) / rate
        noise = np.random.default_rng(16).normal(0, .03, len(source_times))
        channels = [dict(offset_seconds=0., drift=0.),
                    dict(offset_seconds=.01, drift=40e-6),
                    dict(offset_seconds=-.005, drift=-20e-6)]
        snapshots = []
        for row in channels:
            audio = np.interp((times - row["offset_seconds"]) / (1 + row["drift"]),
                              source_times, noise)
            snapshots.append((rate * 2, audio[rate * 2:]))
        result = aligned_window(snapshots, dict(channels=channels), rate, 2.5)
        self.assertIsNotNone(result)
        _, aligned = result
        self.assertLess(np.mean((aligned[0] - aligned[1]) ** 2), .0002)

    def test_real_pipeline_to_ros_mailbox(self):
        rate = 16000
        positions = np.array([[-.1, -.057735], [.1, -.057735], [0, .11547]])
        vector = np.array([-np.sin(np.pi / 4), np.cos(np.pi / 4)])
        times = np.arange(rate * 3) / rate
        source_times = np.arange(-rate, rate * 4) / rate
        source = np.random.default_rng(18).normal(0, .03, len(source_times))
        audio = [np.interp(times + point @ vector / 343, source_times, source) for point in positions]
        recognizer = Mock()
        recognizer.identify.return_value = dict(status="recognized", user_id="U_A")
        with patch("src.live.time.time", return_value=100.):
            payload, diagnostics = observation(audio, rate, positions, recognizer, 100., 100.)
        self.assertEqual(diagnostics["status"], "observed")
        self.assertLessEqual(abs(payload["azimuth_deg"] - 45), 2)
        mailbox = ros_module.FeatureMailbox()
        features = dict(timestamp=100., source="voice_detect", recognition=diagnostics["recognition"],
                        direction=diagnostics["direction"])
        mailbox.update(features)
        messages = ros_module.topic_messages(mailbox.snapshot(101.))
        self.assertEqual(messages[ros_module.TOPIC],
                         dict(user_id="U_A", location="", timestamp=100., source="voice_detect"))
        self.assertIsNone(mailbox.snapshot(104.))
        self.assertFalse(mailbox.update(dict(features, timestamp=99.,
                                             recognition=dict(status="recognized", user_id="U_B"))))
        self.assertEqual(mailbox.snapshot(101.)["recognition"]["user_id"], "U_A")

    def test_work_area_hysteresis_and_confirmation(self):
        tracker = WorkAreaTracker(.5)
        angles = [0, 0, 0, 49, 55, 47, 56, 57, 58, 42, 35, 42, -90, -89, -88]
        expected = ["", "", "B", "B", "B", "B", "B", "B", "A", "A", "A", "A", "A", "A", "C"]
        for index, (angle, area) in enumerate(zip(angles, expected)):
            with self.subTest(angle=angle, expected=area):
                self.assertEqual(tracker.update(dict(status="ok", azimuth_deg=angle), index * .5), area)

    def test_work_area_clears_when_speech_is_lost_or_direction_is_behind(self):
        tracker = WorkAreaTracker(.5)
        left = dict(status="ok", azimuth_deg=90)
        rear = dict(status="ok", azimuth_deg=180)
        silence = dict(status="no_signal", azimuth_deg=None)
        for i, result in enumerate([left, left, left, silence, silence, left, left, left, rear, rear, rear]):
            expected = ["", "", "A", "A", "", "", "", "A", "A", "A", ""][i]
            self.assertEqual(tracker.update(result, .5 * i), expected)

    def test_work_area_needs_new_observations_and_resets_across_a_capture_gap(self):
        tracker = WorkAreaTracker(.5)
        right = dict(status="ok", azimuth_deg=-90)
        self.assertEqual(tracker.update(right, 0), "")
        self.assertEqual(tracker.update(right, 0), "")
        self.assertEqual(tracker.update(right, 5), "")
        self.assertEqual(tracker.update(right, 5.5), "")
        self.assertEqual(tracker.update(right, 6), "C")
        self.assertEqual(tracker.update(dict(status="error"), 6.5), "")

    def test_ros_keeps_confirmed_work_area_until_a_new_speech_turn(self):
        rate = 16000
        ends = (1.5, 2., 2.5, 3., 3.5, 4., 4.5, 5., 5.5)
        audio = np.zeros(round(5.5 * rate))
        audio[:round(3.6 * rate)] = .1
        audio[round(3.9 * rate):] = .2
        capture = Mock(started_at=100.)
        capture.snapshots.side_effect = [[(0, audio[:round(end * rate)])] * 4 for end in ends]
        angles = (90, 90, 90, None, -90, -90, -90, -90, -90)
        seen = []

        def measure(tracks):
            seen.append(tracks[0])
            angle = angles[len(seen) - 1]
            return dict(status="ok" if angle is not None else "ambiguous", azimuth_deg=angle)

        config = dict(enable_speaker_recognition=False, localization_method="speech_level",
                      speech_gap_seconds=.2, sample_rate_hz=rate, devices=[1, 2, 3, 4])
        geometry = dict(geometry_measured=True, positions_m=[[.4, .43, 0], [-.4, .43, 0],
                                                            [-.4, -.43, 0], [.4, -.43, 0]])
        events = []
        with patch("src.live.LiveCapture") as factory, \
             patch.object(SpeechTurn, "has_speech", side_effect=lambda frame, _: np.any(frame)), \
             patch("src.level_localization.LevelLocator", return_value=Mock(side_effect=measure)), \
             patch("src.live.time.time", side_effect=[100 + end for end in ends for _ in range(2)]), \
             patch("src.live.time.sleep"):
            factory.return_value.__enter__.return_value = capture
            run_live_config(config, events.append, Mock(side_effect=[False] * len(ends) + [True]),
                            geometry=geometry, track_speech_turn=True)

        mailbox = ros_module.FeatureMailbox()
        locations, statuses, turns = [], [], []
        for event in events:
            if event["kind"] != "features":
                continue
            data = event["data"]
            turns.append(data["speech_turn_start_sample"])
            mailbox.update(data)
            messages = ros_module.topic_messages(mailbox.snapshot(data["timestamp"]))
            locations.append(messages[ros_module.TOPIC]["location"])
            self.assertEqual(messages[ros_module.DIRECTION_TOPIC]["location"], locations[-1])
            statuses.append(messages[ros_module.DIRECTION_TOPIC]["status"])
        self.assertEqual(turns[:5], [0] * 5)
        self.assertEqual(turns[5:], [round(3.9 * rate)] * 4)
        self.assertFalse(np.any(seen[5] == .1))
        self.assertEqual(locations, ["", "", "A", "A", "A", "", "", "C", "C"])
        self.assertEqual(statuses[3], "ok")

    def test_ros_clears_location_on_silence_and_ignores_stale_turn(self):
        mailbox = ros_module.FeatureMailbox()

        def publish(at, turn, area, status="ok"):
            return mailbox.update(dict(timestamp=at, source="voice_detect", speech_turn_start_sample=turn,
                                       recognition=dict(status="recognized", user_id="U_A"),
                                       direction=dict(status=status, work_area=area)))

        publish(100., 0, "B")
        self.assertFalse(publish(99., None, "", "no_signal"))
        self.assertEqual(ros_module.topic_messages(mailbox.snapshot(100.))[ros_module.TOPIC]["location"], "B")
        publish(100.5, 0, "C")
        messages = ros_module.topic_messages(mailbox.snapshot(100.5))
        self.assertEqual(messages[ros_module.DIRECTION_TOPIC],
                         dict(status="ok", location="B", timestamp=100.5, source="voice_detect"))
        publish(101., None, "B", "no_signal")
        messages = ros_module.topic_messages(mailbox.snapshot(101.))
        self.assertEqual(messages[ros_module.TOPIC]["location"], "")
        self.assertEqual(messages[ros_module.DIRECTION_TOPIC]["status"], "no_signal")

    def test_silence_and_stale_inference_do_not_refresh_identity(self):
        audio = [np.zeros(48000)] * 3
        recognizer = Mock()
        recognizer.identify.return_value = dict(status="unusable_audio", user_id="")
        payload, _ = observation(audio, 16000, np.zeros((3, 2)), recognizer, 100., 101.)
        self.assertIsNone(payload)
        recognizer.reset_mock()
        payload, _ = observation(audio, 16000, np.zeros((3, 2)), recognizer, 100., 104.)
        self.assertIsNone(payload)
        recognizer.identify.assert_not_called()

    def test_speech_turn_keeps_id_and_restarts_after_pause(self):
        with patch("src.speakers.SpeakerEngine") as engine:
            engine.return_value.database.return_value = {"speakers": {"U_A": {}, "U_B": {}}}
            recognizer = Recognizer(Path("db.json"), .65, .08, 1.5, .8)
        recognizer.has_speech = lambda frame, rate: frame[0] != 0
        recognizer.engine.identify_speech.side_effect = [
            dict(status="recognized", user_id="U_A"),
            dict(status="unknown", user_id=""),
            dict(status="recognized", user_id="U_B"),
        ]
        self.assertEqual(recognizer.min_speech_seconds, 1.2)
        rate, frame = 16000, 480
        captured = []

        def observe(marker, frames):
            captured.extend([marker] * frames)
            window = np.repeat(captured[-50:], frame)
            return recognizer.identify_window(window, rate, len(captured) * frame)

        self.assertEqual(observe(1, 45)[0]["user_id"], "U_A")
        self.assertEqual(observe(0, 10)[0]["user_id"], "U_A")
        self.assertEqual(observe(2, 10)[0]["user_id"], "U_A")
        self.assertEqual(recognizer.engine.identify_speech.call_count, 1)
        self.assertEqual(observe(0, 28)[0]["status"], "insufficient_speech")
        result, offset = observe(2, 10)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["detected_speech_seconds"], .3)
        self.assertGreater(offset, 0)
        self.assertEqual(observe(2, 30)[0]["status"], "unknown")
        np.testing.assert_array_equal(recognizer.engine.identify_speech.call_args.args[0],
                                      np.full(frame * 40, 2))
        self.assertEqual(observe(2, 10)[0]["user_id"], "U_B")

    def test_sparse_speech_accumulates_across_windows_with_short_pauses(self):
        with patch("src.speakers.SpeakerEngine") as engine, patch("webrtcvad.Vad") as vad:
            engine.return_value.database.return_value = {"speakers": {"U_A": {}}}
            recognizer = Recognizer(Path("db.json"), .65, .08, 1.5, .8, vad_mode=1)
        vad.assert_called_once_with(1)
        recognizer.has_speech = lambda block, rate: block[0] != 0
        recognizer.engine.identify_speech.return_value = dict(status="recognized", user_id="U_A")
        rate = 16000
        # 0.45 seconds of voice separated by pauses shorter than the configured gap.
        audio = np.tile(np.r_[np.full(7200, .1), np.zeros(7200)], 3)
        for end, detected in [(16000, .54), (32000, 1.08), (43200, 1.35)]:
            window = audio[max(0, end - rate):end]
            result, _ = recognizer.identify_window(window, rate, end, history=audio[:end])
            self.assertEqual(result["detected_speech_seconds"], detected)
            if detected < 1.2:
                self.assertEqual(result["status"], "pending")
                recognizer.engine.identify_speech.assert_not_called()
        self.assertEqual(result["user_id"], "U_A")
        recognizer.engine.identify_speech.assert_called_once()
        np.testing.assert_array_equal(recognizer.engine.identify_speech.call_args.args[0],
                                      np.full(21600, .1))

    def test_held_speaker_is_old_and_unknown_clears_it(self):
        mailbox = ros_module.FeatureMailbox()

        def publish(status, user_id, timestamp, direction_status="ok", work_area=""):
            mailbox.update(dict(timestamp=timestamp, source="voice_detect",
                                recognition=dict(status=status, user_id=user_id),
                                direction=dict(status=direction_status, azimuth_deg=30, work_area=work_area)))
            return ros_module.topic_messages(mailbox.snapshot(timestamp))

        publish("recognized", "U_A", 100.)
        held = publish("insufficient_speech", "", 105., work_area="B")
        self.assertEqual(held[ros_module.TOPIC]["user_id"], "")
        self.assertEqual(held[ros_module.TOPIC]["timestamp"], 105.)
        self.assertEqual(held[ros_module.RECOGNITION_TOPIC]["status"], "held")
        self.assertEqual(held[ros_module.RECOGNITION_TOPIC]["user_id"], "U_A")
        self.assertEqual(held[ros_module.RECOGNITION_TOPIC]["timestamp"], 100.)
        self.assertEqual(held[ros_module.TOPIC]["location"], "B")
        self.assertEqual(held[ros_module.DIRECTION_TOPIC],
                         dict(status="ok", location="B", timestamp=105., source="voice_detect"))
        brief_loss = publish("insufficient_speech", "", 105.5, "no_signal", "B")
        self.assertEqual(brief_loss[ros_module.DIRECTION_TOPIC]["location"], "B")
        pending = publish("pending", "", 106., "no_signal")
        self.assertEqual(pending[ros_module.RECOGNITION_TOPIC]["user_id"], "")
        self.assertEqual(pending[ros_module.TOPIC], dict(user_id="", location="",
                                                        timestamp=106., source="voice_detect"))
        unknown = publish("unknown", "", 107., "ambiguous")
        self.assertEqual(unknown[ros_module.RECOGNITION_TOPIC]["status"], "unknown")
        self.assertEqual(unknown[ros_module.TOPIC]["user_id"], "")
        self.assertEqual(unknown[ros_module.TOPIC]["location"], "")
        silence = publish("insufficient_speech", "", 110.)
        self.assertEqual(silence[ros_module.RECOGNITION_TOPIC]["user_id"], "")
        known = publish("recognized", "U_B", 111., "disabled")
        self.assertEqual(known[ros_module.TOPIC]["user_id"], "U_B")
        self.assertEqual(known[ros_module.TOPIC]["location"], "")
        self.assertIsNone(mailbox.snapshot(115.))
        publish("unknown", "", 116.)
        self.assertEqual(publish("insufficient_speech", "", 117.)[ros_module.RECOGNITION_TOPIC]["user_id"], "")

    def test_live_accepts_one_second_window_and_rejects_shorter(self):
        config = dict(enable_speaker_recognition=True, enable_localization=False, window_seconds=1.0,
                      database="speakers.json")
        with patch("src.live.read_json", return_value=config), patch("src.live.Recognizer", return_value=None) as recognizer:
            run_live("config.json", Mock(), stop=lambda: True)
            self.assertEqual(recognizer.call_args.args[-2], 1.0)
            config["window_seconds"] = .99
            with self.assertRaisesRegex(ValueError, "window_seconds"):
                run_live("config.json", Mock(), stop=lambda: True)

    def test_live_can_identify_after_point_six_seconds_of_voiced_audio(self):
        with patch("src.speakers.SpeakerEngine") as engine:
            engine.return_value.database.return_value = {"speakers": {"U_A": {}}}
            engine.return_value.identify_speech.return_value = dict(status="recognized", user_id="U_A")
            recognizer = Recognizer(Path("db.json"), .48, .08, 1.5, .8, min_speech_seconds=.6)
        recognizer.has_speech = lambda *_: True
        rate = 16000
        audio = np.full(9600, .1)
        pending, _ = recognizer.identify_window(audio[:-480], rate, len(audio) - 480)
        self.assertEqual(pending["status"], "pending")
        recognized, _ = recognizer.identify_window(audio, rate, len(audio))
        self.assertEqual(recognized["user_id"], "U_A")
        recognizer.engine.identify_speech.assert_called_once()

    def test_array_recognition_prefers_clear_speech_and_keeps_the_source_for_that_turn(self):
        rate = 16000
        with patch("src.speakers.SpeakerEngine") as engine, patch("webrtcvad.Vad") as vad:
            vad.return_value.is_speech.return_value = True
            engine.return_value.database.return_value = {"speakers": {"U_C": {}}}
            engine.return_value.identify_speech.return_value = dict(status="recognized", user_id="U_C")
            recognizer = Recognizer(Path("db.json"), .48, .08, 1.5, .8, min_speech_seconds=.6)
            time = np.arange(2 * rate) / rate
            tone = np.sin(2 * np.pi * 440 * time)
            noise_in_a = .08 * tone
            voice_in_c = .03 * tone * (time >= .6)
            later_voice_in_b = .09 * tone * (time >= 1.5)
            tracks = np.array([noise_in_a, later_voice_in_b, voice_in_c, np.zeros_like(tone)])
            first, _ = recognizer.identify_window(tracks[:, :24000], rate, 24000)
            second, _ = recognizer.identify_window(tracks[:, -24000:], rate, 32000, history=tracks)

        self.assertEqual(first["microphone"], "C")
        self.assertEqual(second, first)
        sent_audio = recognizer.engine.identify_speech.call_args.args[0]
        self.assertLessEqual(float(np.max(np.abs(sent_audio))), .031)
        recognizer.engine.identify_speech.assert_called_once()


if __name__ == "__main__":
    unittest.main()
