"""Estimate coarse azimuth from relative microphone levels."""
import numpy as np
from scipy.signal import butter, sosfilt

from src.common import load_tracks, read_json
from src.localization import array_measurement_origin, in_robot_frame, measured_positions, robot_frame


class LevelLocator:
    def __init__(self, positions, rate, reference_dbfs=None, *, speech_only=False, use_array_origin=False):
        self.count = len(positions)
        self.speech = None
        if speech_only:
            from src.speech_levels import SpeechLevels
            self.speech = SpeechLevels(rate)
        self.frame_size = round(rate * .25)
        self.band = butter(4, [350, min(5000, rate * .45)], fs=rate, btype="bandpass", output="sos")
        reference = np.zeros(self.count) if reference_dbfs is None else np.asarray(reference_dbfs, dtype=float)
        if reference.ndim != 1 or len(reference) < self.count or not np.isfinite(reference).all():
            raise ValueError("Provide a finite level_reference_dbfs value for each active channel in A/B/C/D order")
        reference = reference[:self.count]
        self.gain = reference - reference.mean()
        self.angles = np.arange(-180, 180, .5)
        bearings = np.deg2rad(self.angles)[None, :]
        radii = np.geomspace(.10, 6, 250)[:, None]
        center = np.zeros(3) if use_array_origin else np.mean(positions, axis=0)
        x = -radii * np.sin(bearings)
        y = radii * np.cos(bearings)
        points = np.stack([x, y, np.zeros_like(x)], axis=-1)
        distances = np.linalg.norm(points[:, :, None, :] - (positions - center), axis=-1)
        patterns = -20 * np.log10(np.maximum(distances, .03))
        self.patterns = patterns - patterns.mean(axis=-1, keepdims=True)

    def __call__(self, audio):
        if len(audio) != self.count:
            raise ValueError("Audio channel count differs from the level geometry")
        length = min(map(len, audio))
        result = dict(method="level", speech_only=self.speech is not None, azimuth_deg=None, zone=None)
        if self.speech is not None:
            median, used = self.speech.measure(np.asarray([track[:length] for track in audio]))
            result["detected_speech_seconds"] = round(used * .03, 2)
            if median is None:
                return dict(result, status="no_signal", reason="等待清楚的人聲")
        else:
            count = length // self.frame_size
            if not count:
                return dict(result, status="no_signal", reason="Audio window is shorter than 250 ms")
            frames = np.asarray([track[:count * self.frame_size] for track in audio])
            filtered = sosfilt(self.band, frames).reshape(self.count, count, self.frame_size)
            levels = 10 * np.log10(np.maximum(np.mean(filtered ** 2, axis=-1), 1e-12))
            usable = (levels.max(axis=0) >= -62) & (levels.min(axis=0) >= -80)
            used = int(usable.sum())
            if used < (count + 1) // 2:
                return dict(result, status="no_signal", reason="Too little audible input on all active channels")
            median = np.median(levels[:, usable], axis=1)
        relative = median - median.mean() - self.gain
        result.update(level_dbfs=np.round(median, 1).tolist(),
                      relative_db=np.round(relative, 1).tolist(), usable_frames=used)
        if np.ptp(relative) < 2.5:
            return dict(result, status="ambiguous", reason="Channel levels are too similar")
        errors = np.mean((self.patterns - relative) ** 2, axis=-1)
        radius_index, angle_index = np.unravel_index(errors.argmin(), errors.shape)
        residual = float(np.sqrt(errors[radius_index, angle_index]))
        angle = float(self.angles[angle_index])
        result.update(best_candidate_azimuth_deg=angle, fit_rms_db=round(residual, 2))
        if residual > 2.5:
            return dict(result, status="ambiguous", reason="Relative levels do not match a single source")
        zones = ("front", "left", "rear", "right")
        zone = zones[int(np.floor((angle + 45) / 90)) % len(zones)]
        return dict(result, status="ok", azimuth_deg=angle, zone=zone)


def locate_level(files, config_path, start, end):
    rate, tracks = load_tracks(files)
    if not np.isfinite([start, end]).all() or not 0 <= start < end <= min(map(len, tracks)) / rate:
        raise ValueError("Analysis interval is outside the recording")
    geometry = read_json(config_path)
    positions = measured_positions(geometry, len(tracks))
    use_array_origin = array_measurement_origin(geometry) is not None
    locator = LevelLocator(positions, rate, geometry.get("level_reference_dbfs"), use_array_origin=use_array_origin)
    audio = [track[round(start * rate):round(end * rate)] for track in tracks]
    return in_robot_frame(locator(audio), robot_frame(geometry, positions, use_array_origin=use_array_origin))
