import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.common import ROOT, read_json, save_json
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
                         dict(user_id="U_A", location="none", timestamp=100., source="voice_detect"))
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

    def test_ros_work_area_covers_both_halves_and_leaves_centerline_unassigned(self):
        cases = [(1, "B"), (90, "B"), (179, "B"), (-1, "A"), (-90, "A"), (-179, "A"),
                 (270, "A"), (0, ""), (180, ""), (-180, "")]
        for angle, expected in cases:
            with self.subTest(angle=angle):
                tracker = WorkAreaTracker(.5, left_right=True)
                direction = dict(status="ok", azimuth_deg=angle)
                self.assertEqual([tracker.update(direction, t) for t in (0, .5, 1)], ["", "", expected])

    def test_ros_keeps_confirmed_work_area_until_a_new_area_is_confirmed(self):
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
            statuses.append(messages[ros_module.DIRECTION_TOPIC]["status"])
        self.assertEqual(turns[:5], [0] * 5)
        self.assertEqual(turns[5:], [round(3.9 * rate)] * 4)
        self.assertFalse(np.any(seen[5] == .1))
        self.assertEqual(locations, ["none", "none", "B", "B", "B", "B", "B", "A", "A"])
        self.assertEqual(statuses[3], "ambiguous")

    def test_ros_publishes_none_for_unconfirmed_identity_fields(self):
        mailbox = ros_module.FeatureMailbox()
        expected = dict(user_id="none", location="none", timestamp=100., source="voice_detect")
        self.assertEqual(mailbox.messages(100.), {ros_module.TOPIC: expected})
        mailbox.update(dict(timestamp=101., source="voice_detect", recognition=dict(status="pending", user_id=""),
                            direction=dict(status="no_signal", work_area="")))
        messages = mailbox.messages(101.)
        self.assertEqual(messages[ros_module.TOPIC], dict(expected, timestamp=101.))
        self.assertEqual(messages[ros_module.RECOGNITION_TOPIC]["user_id"], "")
        self.assertEqual(mailbox.messages(105.), {ros_module.TOPIC: dict(expected, timestamp=105.)})
        mailbox.update(dict(timestamp=106., source="voice_detect", recognition=dict(status="unknown", user_id=""),
                            direction=dict(status="ok", work_area="B")))
        self.assertEqual(mailbox.messages(106.)[ros_module.TOPIC], dict(expected, location="B", timestamp=106.))

    def test_ros_retains_identity_over_silence_and_a_worker_gap(self):
        mailbox = ros_module.FeatureMailbox()

        def publish(at, turn, area, status="ok", user_id="U_A"):
            return mailbox.update(dict(timestamp=at, source="voice_detect", speech_turn_start_sample=turn,
                                       recognition=dict(status="recognized" if user_id else "unknown", user_id=user_id),
                                       direction=dict(status=status, work_area=area)))

        publish(100., 0, "A")
        self.assertFalse(publish(99., 1, "B", user_id="out_of_order"))
        self.assertEqual(mailbox.messages(100.)[ros_module.TOPIC]["location"], "A")
        publish(100.5, 0, "B", user_id="")
        self.assertEqual(mailbox.messages(100.5)[ros_module.TOPIC],
                         dict(user_id="U_A", location="B", timestamp=100.5, source="voice_detect"))
        publish(101., None, "A", "no_signal", user_id="")
        messages = mailbox.messages(101.)
        self.assertEqual(messages[ros_module.TOPIC]["location"], "B")
        self.assertEqual(messages[ros_module.DIRECTION_TOPIC]["status"], "no_signal")
        for now in (105., 120.):
            self.assertEqual(mailbox.messages(now), {ros_module.TOPIC: dict(
                user_id="U_A", location="B", timestamp=now, source="voice_detect")})
        publish(121., 10, "", user_id="U_B")
        self.assertEqual(mailbox.messages(121.)[ros_module.TOPIC],
                         dict(user_id="U_B", location="B", timestamp=121., source="voice_detect"))
        publish(122., 10, "C", user_id="")
        self.assertEqual(mailbox.messages(122.)[ros_module.TOPIC]["location"], "A")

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

    def test_recognition_diagnostics_preserve_observation_time_while_identity_holds(self):
        mailbox = ros_module.FeatureMailbox()

        def publish(status, user_id, timestamp, direction_status="ok", work_area=""):
            mailbox.update(dict(timestamp=timestamp, source="voice_detect",
                                recognition=dict(status=status, user_id=user_id),
                                direction=dict(status=direction_status, azimuth_deg=30, work_area=work_area)))
            return ros_module.topic_messages(mailbox.snapshot(timestamp))

        publish("recognized", "U_A", 100.)
        held = publish("insufficient_speech", "", 105., work_area="B")
        self.assertEqual(held[ros_module.TOPIC]["user_id"], "U_A")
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
        self.assertEqual(pending[ros_module.TOPIC], dict(user_id="U_A", location="B",
                                                        timestamp=106., source="voice_detect"))
        unknown = publish("unknown", "", 107., "ambiguous")
        self.assertEqual(unknown[ros_module.RECOGNITION_TOPIC]["status"], "unknown")
        self.assertEqual(unknown[ros_module.TOPIC]["user_id"], "U_A")
        self.assertEqual(unknown[ros_module.TOPIC]["location"], "B")
        silence = publish("insufficient_speech", "", 110.)
        self.assertEqual(silence[ros_module.RECOGNITION_TOPIC]["user_id"], "")
        known = publish("recognized", "U_B", 111., "disabled")
        self.assertEqual(known[ros_module.TOPIC]["user_id"], "U_B")
        self.assertEqual(known[ros_module.TOPIC]["location"], "none")
        self.assertIsNone(mailbox.snapshot(115.))
        publish("unknown", "", 116.)
        self.assertEqual(publish("insufficient_speech", "", 117.)[ros_module.RECOGNITION_TOPIC]["user_id"], "")

    def test_live_accepts_one_second_window_and_rejects_shorter(self):
        config = dict(enable_speaker_recognition=True, enable_localization=False, window_seconds=1.0,
                      database="speakers.json", speaker_fixed_a=True)
        with patch("src.live.read_json", return_value=config), patch("src.live.Recognizer", return_value=None) as recognizer:
            run_live("config.json", Mock(), stop=lambda: True)
            self.assertEqual(recognizer.call_args.args[-2], 1.0)
            self.assertTrue(recognizer.call_args.kwargs["fixed_a"])
            config["window_seconds"] = .99
            with self.assertRaisesRegex(ValueError, "window_seconds"):
                run_live("config.json", Mock(), stop=lambda: True)

    def test_direct_node_uses_saved_ui_thresholds_when_configured(self):
        config = dict(enable_speaker_recognition=True, enable_localization=False, database="speakers.json",
                      threshold=.48, margin=.08, speaker_thresholds_from_ui=True)
        settings = {"speaker": {"threshold": "0.35", "margin": "0.14"}}
        for saved, expected in ((settings, (.35, .14)), (FileNotFoundError(), (.48, .08))):
            with self.subTest(saved=saved), patch("src.live.read_json", side_effect=[config, saved]), \
                    patch("src.live.Recognizer", return_value=None) as recognizer:
                run_live("config.json", Mock(), stop=lambda: True)
            self.assertEqual(recognizer.call_args.args[1:3], expected)

    def test_live_uses_same_point_correction_with_local_pairing_and_separate_geometry(self):
        config = read_json(ROOT / "config" / "live.json")
        config.update(enable_speaker_recognition=False, localization_method="level", array_config="workbench.json")
        self.assertNotIn("devices", config)
        calibration = read_json(ROOT / "config" / "array_level.json")["level_reference_dbfs"]
        saved = {"array": {"device_endpoints": ["a", "b", "c", "d"], "level_reference_dbfs": calibration}}
        geometry = dict(geometry_measured=True, positions_m=[[.4, .4, 0], [-.4, .4, 0],
                                                             [-.4, -.4, 0], [.4, -.4, 0]],
                        level_reference_dbfs=None)
        inputs = [dict(index=index, endpoint_id=endpoint) for index, endpoint in
                  [(30, "c"), (31, "a"), (32, "virtual"), (34, "b"), (36, "d")]]
        events = []
        with TemporaryDirectory() as fresh, patch("src.live.ROOT", Path(fresh)), \
                patch("src.live.wasapi_inputs", return_value=inputs) as enumerate_inputs, \
                patch("src.live.LiveCapture") as capture:
            root = Path(fresh)
            config_path = root / "config" / "live.json"
            save_json(config_path, config)
            save_json(root / config["array_config"], geometry)
            with self.assertRaisesRegex(ValueError, "完成麥克風配對"):
                run_live(config_path, Mock(), stop=lambda: True)
            enumerate_inputs.assert_not_called()
            capture.assert_not_called()

            def open_capture(devices, *_):
                self.assertEqual(devices, [31, 34, 30, 36])
                self.assertEqual(events[0]["level_correction_db"], dict(A=-1.08, B=1.02, C=-.40, D=.46))
                return capture.return_value

            save_json(root / "data" / "ui_settings.json", saved)
            capture.side_effect = open_capture
            run_live(config_path, events.append, stop=lambda: True)
        self.assertEqual([event["phase"] for event in events], ["level_reference_applied", "ready"])

    def test_live_can_identify_after_configured_voiced_duration(self):
        rate = 16000
        for minimum in (.45, .6):
            with self.subTest(minimum=minimum), patch("src.speakers.SpeakerEngine") as engine:
                engine.return_value.database.return_value = {"speakers": {"U_A": {}}}
                engine.return_value.identify_speech.return_value = dict(status="recognized", user_id="U_A")
                recognizer = Recognizer(Path("db.json"), .48, .08, 1.5, .8, min_speech_seconds=minimum)
                recognizer.has_speech = lambda *_: True
                audio = np.full(round(rate * minimum), .1)
                pending, _ = recognizer.identify_window(audio[:-480], rate, len(audio) - 480)
                self.assertEqual(pending["status"], "pending")
                recognizer.engine.identify_speech.assert_not_called()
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

    def test_fixed_a_waits_for_a_and_does_not_fall_back_to_clearer_b(self):
        rate = 16000
        time = np.arange(round(1.8 * rate)) / rate
        tone = np.sin(2 * np.pi * 440 * time)
        tracks = np.array([.03 * tone * (time >= .8), .09 * tone * (time >= .27),
                           np.zeros_like(tone), np.zeros_like(tone)])
        with patch("src.speakers.SpeakerEngine") as engine, patch("webrtcvad.Vad") as vad:
            vad.return_value.is_speech.return_value = True
            engine.return_value.database.return_value = {"speakers": {"U_A": {}}}
            engine.return_value.identify_speech.return_value = dict(status="unknown", user_id="")
            recognizer = Recognizer(Path("db.json"), .48, .08, 1.5, .8, min_speech_seconds=.6, fixed_a=True)
            first, _ = recognizer.identify_window(tracks[:, :14400], rate, 14400)
            self.assertEqual((first["status"], first["microphone"]), ("pending", "A"))
            recognizer.engine.identify_speech.assert_not_called()
            final, _ = recognizer.identify_window(tracks[:, -24000:], rate, tracks.shape[1], history=tracks)

        self.assertEqual((final["status"], final["microphone"]), ("unknown", "A"))
        recognizer.engine.identify_speech.assert_called_once()
        sent_audio = recognizer.engine.identify_speech.call_args.args[0]
        self.assertAlmostEqual(float(np.max(np.abs(sent_audio))), .03)

    def test_preferred_b_uses_a_only_as_a_fallback(self):
        rate, frame_size = 16000, 480
        cases = [(15, True, "B", [.02]), (15, False, "A", [.02, .01]),
                 (14, True, "A", [.01])]
        for b_frames, b_recognized, expected, attempted in cases:
            with self.subTest(b_frames=b_frames, b_recognized=b_recognized), patch("src.speakers.SpeakerEngine") as engine:
                engine.return_value.database.return_value = {"speakers": {"U": {}}}
                recognizer = Recognizer(Path("db.json"), .35, .08, 1.5, .8, min_speech_seconds=.45,
                                        preferred_inputs=(1, 0))
                recognizer.input_frames = [[(np.full(frame_size, .01), 5.)] * 15,
                                           [(np.full(frame_size, .02), 3.)] * b_frames,
                                           [(np.full(frame_size, .03), 99.)] * 15]

                def identify(audio, *_):
                    if audio[0] == .02 and not b_recognized:
                        return dict(status="unknown", user_id="")
                    return dict(status="recognized", user_id="U")

                recognizer.engine.identify_speech.side_effect = identify
                result, _ = recognizer.identify_inputs(rate, 0, frame_size)
                self.assertEqual((result["status"], result["microphone"]), ("recognized", expected))
                self.assertEqual([call.args[0][0] for call in recognizer.engine.identify_speech.call_args_list], attempted)

    def test_speaker_only_capture_includes_the_preferred_b_input(self):
        config = dict(enable_speaker_recognition=True, enable_localization=False, database="speakers.json",
                      devices=[32, 30, 36, 31], speaker_input_order=["B", "A"])
        with patch("src.live.read_json", return_value=config), patch("src.live.Recognizer") as recognizer, \
                patch("src.live.LiveCapture") as capture:
            run_live("config.json", Mock(), stop=lambda: True)
        self.assertEqual(recognizer.call_args.kwargs["preferred_inputs"], (1, 0))
        self.assertEqual(capture.call_args.args[0], [32, 30])


if __name__ == "__main__":
    unittest.main()
