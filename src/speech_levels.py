from math import gcd

import numpy as np
import webrtcvad
from scipy.signal import butter, resample_poly, sosfilt


class SpeechLevels:
    """Measure the same speech frames on every microphone, above local noise."""

    rate = 16000
    frame_size = 480

    def __init__(self, capture_rate):
        factor = gcd(self.rate, capture_rate)
        self.up, self.down = self.rate // factor, capture_rate // factor
        self.band = butter(4, [350, 5000], fs=self.rate, btype="bandpass", output="sos")
        self.background_power = None

    def measure(self, audio):
        audio = resample_poly(audio, self.up, self.down, axis=-1)
        frame_count = audio.shape[1] // self.frame_size
        if frame_count < 6:
            return None, 0
        samples = audio[:, :frame_count * self.frame_size]
        frames = samples.reshape(len(audio), frame_count, self.frame_size)
        power = np.mean(sosfilt(self.band, samples).reshape(frames.shape) ** 2, axis=-1)
        # Quiet USB recordings need a detection-only boost. Keep one gain for all channels.
        gain = np.clip(.025 / max(1e-8, np.sqrt(np.percentile(power.max(axis=0), 90))), 1, 8)
        pcm = (np.clip(frames * gain, -1, .999969) * 32768).astype("<i2")
        votes = np.zeros(frame_count, dtype=int)
        for track in pcm:
            detector = webrtcvad.Vad(3)
            votes += [detector.is_speech(frame.tobytes(), self.rate) for frame in track]

        local_floor = np.percentile(power, 20, axis=1)
        quiet = votes == 0
        if quiet.sum() >= 6:
            self.background_power = np.median(power[:, quiet], axis=1)
            floor = self.background_power
        elif self.background_power is None:
            floor = local_floor
        else:
            # Constant sound can trigger VAD. A local floor keeps steady noise from
            # passing just because the room used to be quieter.
            floor = np.maximum(self.background_power, local_floor)
        floor = np.maximum(floor, 1e-10)
        ratio = power / floor[:, None]
        usable = ((votes >= 2) & (ratio.max(axis=0) >= 2.5)
                  & (np.count_nonzero(ratio >= 1.5, axis=0) >= 2)
                  & (power.max(axis=0) >= 10 ** (-62 / 10)))
        count = int(usable.sum())
        if count < 6:
            return None, 0
        # Require several frames with a voice-like pitch in two microphones.
        # VAD alone can label intermittent mechanical or broadband noise as speech.
        if self.voiced_frames(frames[:, usable]).sum() < 3:
            return None, 0
        speech_power = np.median(power[:, usable], axis=1) - floor
        if np.count_nonzero(speech_power > 1e-9) < 2:
            return None, 0
        return 10 * np.log10(np.maximum(speech_power, 1e-9)), count

    def voiced_frames(self, frames):
        # Measure repetition at periods corresponding to roughly 80–400 Hz.
        emphasized = frames[..., 1:] - .90 * frames[..., :-1]
        fft_size = 2 * self.frame_size
        spectrum = np.fft.rfft(emphasized, n=fft_size)
        lags = np.arange(self.rate // 400, self.rate // 80 + 1)
        correlation = np.fft.irfft(np.abs(spectrum) ** 2, n=fft_size)[..., lags]
        energy = np.cumsum(emphasized ** 2, axis=-1)
        overlap = energy[..., emphasized.shape[-1] - 1 - lags] * (energy[..., -1, None] - energy[..., lags - 1])
        peak = np.max(correlation / np.sqrt(np.maximum(overlap, 1e-14)), axis=-1)
        return np.count_nonzero(peak > .46, axis=0) >= 2
