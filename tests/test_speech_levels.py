"""Regression coverage for speech-gated level localization."""
import unittest

import numpy as np
from scipy.signal import butter, sosfilt

from src.level_localization import LevelLocator


class SpeechLevelTests(unittest.TestCase):
    rate = 16000
    positions = np.array([[.4, .43, 0], [-.4, .43, 0], [-.4, -.43, 0], [.4, -.43, 0]])

    def setUp(self):
        self.time = np.arange(self.rate * 3) / self.rate
        rng = np.random.default_rng(79)
        band = butter(3, [320, 1750], fs=self.rate, btype="bandpass", output="sos")
        noise = sosfilt(band, rng.normal(size=len(self.time)))
        self.noise = noise * (.009 / np.sqrt(np.mean(noise ** 2)))
        self.locator = LevelLocator(self.positions, self.rate, speech_only=True)

    def render(self, signal, x):
        distances = np.linalg.norm(self.positions - [x, 0, 0], axis=1)
        # Independent shifts approximate the USB sources' sample alignment differences.
        return np.array([np.roll(signal, i * 256) / distance for i, distance in enumerate(distances)])

    def test_steady_and_intermittent_noise_do_not_report_an_angle(self):
        burst = self.noise * ((self.time > .42) & (self.time < .72))
        for signal in (self.noise, burst):
            with self.subTest(steady=signal is self.noise):
                result = self.locator(self.render(signal, .82)[:, :int(self.rate * 1.5)])
                self.assertEqual(result["status"], "no_signal")
                self.assertIsNone(result["azimuth_deg"])
                self.assertEqual(result["detected_speech_seconds"], 0)

    def test_speech_like_signal_is_located_with_noise_on_opposite_side(self):
        phase = 150 * self.time + 1.4 * np.sin(2 * np.pi * .83 * self.time)
        harmonics = [(1, .2), (2, .2), (3, .8), (4, 1), (5, .6), (8, .4), (9, .4), (12, .4), (14, .35)]
        vowel = sum(amplitude * np.sin(2 * np.pi * harmonic * phase) for harmonic, amplitude in harmonics)
        envelope = np.sin(2 * np.pi * 3 * self.time) ** 2
        voice = .034 * vowel * envelope * ((self.time > .8) & (self.time < 2.7))
        noise = self.render(self.noise, .82)
        broadband = LevelLocator(self.positions, self.rate)
        self.assertEqual(broadband(noise[:, :self.rate])["zone"], "right")
        self.assertIsNone(self.locator(noise[:, :self.rate])["azimuth_deg"])

        mixture = self.render(voice, -.85) + noise
        result = self.locator(mixture[:, self.rate // 2:2 * self.rate])
        self.assertEqual(result["zone"], "left")
        self.assertAlmostEqual(result["azimuth_deg"], 90, delta=10)
        self.assertGreater(result["detected_speech_seconds"], .18)
