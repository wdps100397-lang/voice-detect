from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.common import read_json
from src.ui_ros import FeatureMailbox, mock_events, replay_events, topic_messages
from src.webui import Workbench


class RosWorkbenchTests(unittest.TestCase):
    def test_mock_payload_holds_first_work_area_with_an_opposite_angle(self):
        events = []
        with patch("src.ui_ros.time.sleep"):
            mock_events(Mock(return_value=False), events.append)
        mailbox = FeatureMailbox()
        areas = []
        for event in events:
            data = event["data"]
            mailbox.update(data)
            messages = topic_messages(mailbox.snapshot(data["timestamp"]))
            area = messages["/project_a/speaker/identity"]["location"]
            self.assertEqual(area, messages["/project_a/speaker/direction"]["location"])
            areas.append(area)
        self.assertEqual(areas, ["", "", "A", "A", "A", "A", "", "", "", "B", ""])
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

    def test_wav_replay_uses_a_virtual_capture_with_real_capture_settings(self):
        config = dict(sample_rate_hz=16000, window_seconds=1.5, speech_gap_seconds=.8, update_seconds=.5,
                      microphone_count=3, devices=[0, 1, 2], enable_speaker_recognition=False,
                      localization_method="speech_level", capture_mode="exclusive")
        geometry = dict(geometry_measured=True, positions_m=[[.4, .4, 0], [-.4, .4, 0], [-.4, -.4, 0]])
        events = []
        with patch("src.live.LiveCapture") as capture, \
             patch("src.live.SpeechTurn.has_speech", side_effect=lambda frame, _: bool(np.any(frame))), \
             patch("src.level_localization.LevelLocator") as locator, patch("src.live.time.sleep"):
            locator.return_value.side_effect = lambda _: dict(status="ok", azimuth_deg=90)
            replay_events(config, geometry, [np.full(48000, .05)] * 3, lambda: False, events.append)
        capture.assert_not_called()
        self.assertEqual(events[0]["phase"], "ready")
        angles = [event["data"]["direction"]["work_area"] for event in events if event["kind"] == "features"]
        self.assertEqual(angles[:3], ["", "", "A"])
        self.assertEqual(angles[-1], "")


if __name__ == "__main__":
    unittest.main()
