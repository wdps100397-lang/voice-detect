from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.common import read_json
from ros2.voice_detect_node.voice_detect_node.node import FeatureMailbox, topic_messages
from src.ui_ros import mock_events, replay_events
from src.webui import Workbench


class RosWorkbenchTests(unittest.TestCase):
    def test_capture_devices_resolve_paired_endpoints_after_index_changes(self):
        workbench = Workbench(Path("."))
        workbench.devices = [dict(index=30, endpoint_id="b"), dict(index=32, endpoint_id="a"),
                             dict(index=34, endpoint_id="c")]
        self.assertEqual(workbench.capture_devices([30, 34, 32], 3, ["a", "b", "c"]), [32, 30, 34])
        self.assertEqual(workbench.capture_devices([30, 34, 32], 3), [30, 34, 32])
        with self.assertRaises(ValueError):
            workbench.capture_devices([30, 34, 32], 3, ["missing", "b", "c"])

    def test_mock_payload_holds_identity_over_silence_and_updates_new_values(self):
        events = []
        with patch("src.ui_ros.time.sleep"):
            mock_events(Mock(return_value=False), events.append)
        mailbox = FeatureMailbox()
        areas = []
        users = []
        for event in events:
            data = event["data"]
            mailbox.update(data)
            messages = topic_messages(mailbox.snapshot(data["timestamp"]))
            identity = messages["/project_a/speaker/identity"]
            areas.append(identity["location"])
            users.append(identity["user_id"])
        self.assertEqual(areas, ["none", "none", "B", "B", "B", "A", "A", "A", "A", "A", "A"])
        self.assertEqual(users, ["demo_left"] * 7 + ["demo_right"] * 4)
        self.assertEqual(events[5]["data"]["direction"]["azimuth_deg"], -90)

    def test_mock_can_publish_without_microphones_or_a_wav_folder(self):
        chosen = {}

        def launch(config, domain, *_):
            chosen.update(read_json(config), domain=domain)

        with TemporaryDirectory() as folder, patch("src.ui_ros.run_node", side_effect=launch):
            workbench = Workbench(Path(folder))
            workbench.ros_session(dict(mode="mock", publish_test=True, domain=42),
                                  Mock(return_value=False), Mock(), Mock())
        self.assertEqual(chosen, dict(ros_test_source="mock", domain=42))

    def test_live_ros_launch_uses_thresholds_from_the_form(self):
        chosen = {}
        data = dict(mode="live", domain=42, speaker_enabled=True, threshold="0.57", margin="0.16",
                    array=dict(count="3", rate="48000", devices=[1, 2, 3], measured=True,
                               positions=[[.4, .4, 0], [-.4, .4, 0], [-.4, -.4, 0]]))

        def launch(config, *_):
            chosen.update(read_json(config))

        with TemporaryDirectory() as folder:
            workbench = Workbench(Path(folder))
            workbench.devices = [dict(index=index, endpoint_id=str(index)) for index in (1, 2, 3)]
            with patch.object(workbench, "capture_devices", return_value=[1, 2, 3]), \
                    patch("src.ui_ros.run_node", side_effect=launch):
                workbench.ros_session(data, Mock(return_value=False), Mock(), Mock())

        self.assertEqual((chosen["threshold"], chosen["margin"]), (.57, .16))
        self.assertFalse(chosen["speaker_thresholds_from_ui"])
        self.assertFalse(chosen["devices_from_ui_pairing"])
        self.assertEqual(chosen["device_endpoints"], ["1", "2", "3"])

    def test_wav_replay_uses_a_virtual_capture_with_real_capture_settings(self):
        config = dict(sample_rate_hz=16000, window_seconds=1.5, speech_gap_seconds=.8, update_seconds=.5,
                      microphone_count=3, devices=[0, 1, 2], enable_speaker_recognition=False,
                      localization_method="speech_level", capture_mode="exclusive")
        geometry = dict(geometry_measured=True, positions_m=[[.4, .4, 0], [-.4, .4, 0], [-.4, -.4, 0]])
        events = []
        with patch("src.live.LiveCapture") as capture, \
             patch("src.live.wasapi_inputs") as inputs, \
             patch("src.live.SpeechTurn.has_speech", side_effect=lambda frame, _: bool(np.any(frame))), \
             patch("src.level_localization.LevelLocator") as locator, patch("src.live.time.sleep"):
            locator.return_value.side_effect = lambda _: dict(status="ok", azimuth_deg=90)
            replay_events(config, geometry, [np.full(48000, .05)] * 3, lambda: False, events.append)
        capture.assert_not_called()
        inputs.assert_not_called()
        self.assertEqual(events[0]["phase"], "ready")
        angles = [event["data"]["direction"]["work_area"] for event in events if event["kind"] == "features"]
        self.assertEqual(angles[:3], ["", "", "B"])
        self.assertEqual(angles[-1], "")


if __name__ == "__main__":
    unittest.main()
