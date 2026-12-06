
"""Compare three-microphone level localization using recordings from this test session."""
import argparse
import json
from pathlib import Path
import sys

import numpy as np
from scipy.signal import butter, sosfilt

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from src.common import load_tracks, read_json, save_json
from src.localization import measured_positions
from src.work_areas import WorkAreaTracker

CHANNELS = ("ABC", "ABD", "ACD", "BCD", "ABCD")
METHODS = ("range_search_center", "fixed_ring_center", "fixed_ring_same_spot",
           "fixed_ring_uncorrected", "fixed_ring_two_point",
           "equal_band_center", "equal_band_same_spot", "equal_band_two_point")
ANGLES = np.arange(-180.0, 180.0, .5)
WINDOWS = ((1, 4), (4, 7), (7, 10))
REPORT = HERE / "three_mic_comparison.json"
WORK_AREAS = {0: "B", 90: "A", 270: "C"}


def centered(values):
    return values - values.mean(axis=-1, keepdims=True)


def channel_indices(channels):
    return ["ABCD".index(label) for label in channels]


def bearing_error(estimate, truth):
    return float((estimate - truth + 180) % 360 - 180)


def patterns_at(positions, radii, angles):
    angle = np.radians(angles)
    unit_vectors = np.stack((-np.sin(angle), np.cos(angle), np.zeros_like(angle)), axis=-1)
    sources = radii[:, None, None] * unit_vectors
    distances = np.linalg.norm(sources[:, :, None, :] - positions[None, None, :, :], axis=-1)
    return centered(-20 * np.log10(np.maximum(distances, .03)))


def read_audio(folder, channels):
    return load_tracks([folder / f"{label}.wav" for label in channels])


def frame_levels(rate, tracks, interval, band_hz=(350, 5000)):
    frame_size = round(rate * .25)
    first, last = (round(time * rate) for time in interval)
    if not 0 <= first < last <= min(map(len, tracks)) or last - first < frame_size:
        raise ValueError(f"Invalid analysis interval {interval} for the recording.")
    count = (last - first) // frame_size
    audio = np.asarray([track[first:first + count * frame_size] for track in tracks])
    low, high = band_hz
    band = butter(4, [low, min(high, rate * .45)], fs=rate, btype="bandpass", output="sos")
    filtered = sosfilt(band, audio).reshape(len(tracks), count, frame_size)
    return 10 * np.log10(np.maximum(np.mean(filtered**2, axis=-1), 1e-12))


def inputs_for_interval(rate, tracks, interval):
    broadband = frame_levels(rate, tracks, interval)
    bands = ((350, 700), (700, 1400), (1400, 2800), (2800, 5000))
    equal_band = np.mean([frame_levels(rate, tracks, interval, band) for band in bands], axis=0)
    return broadband, equal_band


def audible_levels(frame_db, gate_frame_db=None):
    gate = frame_db if gate_frame_db is None else gate_frame_db
    usable = (gate.max(axis=0) >= -62) & (gate.min(axis=0) >= -80)
    if usable.sum() < (len(usable) + 1) // 2:
        return None
    return centered(np.median(frame_db[:, usable], axis=1))


def calibrate_anchor_ring(positions, anchors, reference, *, fit_channel_bias=False):
    radii = np.geomspace(.65, 6, 220)
    observations = np.asarray([item["levels"] for item in anchors])
    known = np.asarray([item["truth"] for item in anchors])
    theoretical = patterns_at(positions, radii, known)
    differences = observations - theoretical
    if fit_channel_bias:
        # Penalize moving away from the independently measured microphone response.
        prior_weight = .5
        gains = (differences.mean(axis=1) + prior_weight * reference) / (1 + prior_weight)
        cost = np.mean((differences - gains[:, None, :])**2, axis=(1, 2))
        cost += prior_weight * np.mean((gains - reference)**2, axis=1)
    else:
        gains = np.broadcast_to(reference, (len(radii), len(reference)))
        cost = np.mean((differences - reference)**2, axis=(1, 2))
    selection = int(np.argmin(cost))
    return {
        "fixed_radius_m": float(radii[selection]),
        "level_reference_relative_db": gains[selection].tolist(),
        "training_mean_squared_cost_db2": round(float(cost[selection]), 4),
    }


class RingLocator:
    def __init__(self, positions, calibration):
        self.gain = np.asarray(calibration["level_reference_relative_db"])
        radius = calibration["fixed_radius_m"]
        self.radii = np.geomspace(.1, 6, 250) if radius is None else np.asarray([radius])
        self.patterns = patterns_at(positions, self.radii, ANGLES)

    def locate(self, frame_db, gate_frame_db=None):
        observed = audible_levels(frame_db, gate_frame_db)
        if observed is None:
            return {"status": "no_signal", "angle_deg": None}
        corrected = centered(observed - self.gain)
        cost = np.mean((self.patterns - corrected)**2, axis=-1)
        radius_index, angle_index = np.unravel_index(cost.argmin(), cost.shape)
        candidate = float(ANGLES[angle_index])
        residual = float(np.sqrt(cost[radius_index, angle_index]))
        rejected = np.ptp(corrected) < 2.5 or residual > 2.5
        return {
            "status": "ambiguous" if rejected else "ok",
            "angle_deg": None if rejected else candidate,
            "candidate_angle_deg": candidate,
            "radius_m": round(float(self.radii[radius_index]), 3),
            "fit_rms_db": round(residual, 3),
            "relative_levels_db": corrected.round(3).tolist(),
        }


def prepare_profiles(positions, anchors, center, individual):
    yield "range_search_center", {
        "fixed_radius_m": None, "level_reference_relative_db": center.tolist(),
    }
    for name, reference in (("fixed_ring_center", center), ("fixed_ring_same_spot", individual),
                            ("fixed_ring_uncorrected", np.zeros(len(center)))):
        yield name, calibrate_anchor_ring(positions, anchors, reference)
    yield "fixed_ring_two_point", calibrate_anchor_ring(positions, anchors, individual, fit_channel_bias=True)


def score_take(locator, record, indices, *, equal_bands=False):
    truth = record["truth_deg"]
    estimator_outputs = [locator.locate((balanced if equal_bands else full)[indices], full[indices])
                         for full, balanced in record["windows"]]
    main = estimator_outputs[0]
    signed_errors = [bearing_error(item["angle_deg"], truth) for item in estimator_outputs[1:]
                     if item["angle_deg"] is not None]
    signed = None if main["angle_deg"] is None else bearing_error(main["angle_deg"], truth)
    candidate = main.get("candidate_angle_deg")
    classifier = WorkAreaTracker(.5)
    return {
        "take": record["take"], "truth_deg": truth, **main,
        "absolute_error_deg": None if signed is None else abs(signed),
        "candidate_error_deg": None if candidate is None else abs(bearing_error(candidate, truth)),
        "window_angles_deg": [item["angle_deg"] for item in estimator_outputs[1:]],
        "valid_windows": len(signed_errors),
        "window_sample_sd_deg": round(float(np.std(signed_errors, ddof=1)), 2) if len(signed_errors) > 1 else None,
        "expected_static_area": WORK_AREAS.get(truth),
        "estimated_static_area": None if signed is None else (classifier.candidate(main["angle_deg"]) or None),
    }


def metrics(results):
    errors = [row["absolute_error_deg"] for row in results if row["absolute_error_deg"] is not None]
    candidates = [row["candidate_error_deg"] for row in results if row["candidate_error_deg"] is not None]
    areas = [row for row in results if row["expected_static_area"] is not None]
    return {
        "valid_takes": len(errors), "total_takes": len(results),
        "mae_of_valid_takes_deg": round(float(np.mean(errors)), 2) if errors else None,
        "worst_valid_error_deg": max(errors, default=None),
        "valid_windows": sum(row["valid_windows"] for row in results),
        "total_windows": 3 * len(results),
        "correct_static_areas": sum(row["estimated_static_area"] == row["expected_static_area"] for row in areas),
        "tested_static_areas": len(areas),
        "candidate_mae_including_ambiguous_deg": round(float(np.mean(candidates)), 2) if candidates else None,
    }


def evaluate(geometry, positions):
    audit = read_json(HERE / "microphone_channel_diagnosis.json")
    refs = np.asarray(geometry["level_reference_dbfs"])
    individual = np.asarray([audit["same_spot"][label]["level_dbfs"] for label in "ABCD"])
    records = []
    for source in audit["recordings"]:
        rate, tracks = read_audio(ROOT / source["folder"], "ABCD")
        records.append({**source, "windows": [inputs_for_interval(rate, tracks, interval)
                                              for interval in ((1, 10), *WINDOWS)]})
    train = [record for record in records if record["take"].startswith("initial_")]
    test = [record for record in records if record["take"].startswith("new_")]
    candidates = []
    for channels in CHANNELS:
        indices = channel_indices(channels)
        subset = positions[indices]
        anchors = [{"truth": record["truth_deg"], "levels": audible_levels(record["windows"][0][0][indices])}
                   for record in train]
        equal_anchors = [
            {"truth": record["truth_deg"], "levels": audible_levels(balanced[indices], full[indices])}
            for record in train
            for full, balanced in [record["windows"][0]]
        ]
        if any(item["levels"] is None for item in anchors):
            raise ValueError(f"Insufficient signal for the training anchors with channels {channels}.")
        center, same_spot = centered(refs[indices]), centered(individual[indices])
        models = list(prepare_profiles(subset, anchors, center, same_spot))
        models.extend([
            ("equal_band_center", calibrate_anchor_ring(subset, equal_anchors, center)),
            ("equal_band_same_spot", calibrate_anchor_ring(subset, equal_anchors, same_spot)),
            ("equal_band_two_point", calibrate_anchor_ring(subset, equal_anchors, same_spot, fit_channel_bias=True)),
        ])
        for method, calibration in models:
            locator = RingLocator(subset, calibration)
            scores = [score_take(locator, record, indices, equal_bands=method.startswith("equal_band")) for record in test]
            candidates.append({"channels": channels, "method": method, "calibration": calibration,
                               "holdout_metrics": metrics(scores), "holdout_results": scores})
    save_json(REPORT, {
        "method": "Use mean-free in-band levels with the original four-microphone center. The fixed ring adds a source-distance prior learned from the two anchor recordings, and optionally a regularized per-microphone correction. Equal-band variants average levels across four frequency bands before matching, while retaining the broadband signal gate.",
        "limitation": "Phone radius was not independently measured. The model assumes a similar radius in the two training anchors. Four holdout recordings are used for exploratory comparison, and a selected profile still needs a new confirmation round.",
        "training_sources": [{"truth": row["truth_deg"], "folder": row["folder"]} for row in train],
        "holdout_sources": [{"truth": row["truth_deg"], "folder": row["folder"]} for row in test],
        "profiles": candidates,
    })
    for item in candidates:
        print(item["channels"], item["method"], json.dumps(item["holdout_metrics"]),
              [row["angle_deg"] for row in item["holdout_results"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("evaluate", help="Fit from earlier recordings and score the four later recordings.")
    run = commands.add_parser("locate", help="Replay a saved comparison profile on a WAV folder.")
    run.add_argument("folder", type=Path)
    run.add_argument("--channels", choices=CHANNELS, required=True)
    run.add_argument("--method", choices=METHODS, required=True)
    run.add_argument("--start", type=float, default=1)
    run.add_argument("--end", type=float, default=10)
    args = parser.parse_args()
    geometry = read_json(HERE / "array_level.json")
    positions = measured_positions(geometry, 4)
    positions = positions - positions.mean(axis=0)
    if args.command == "evaluate":
        evaluate(geometry, positions)
    else:
        key = (args.channels, args.method)
        profile = next(item for item in read_json(REPORT)["profiles"] if (item["channels"], item["method"]) == key)
        rate, tracks = read_audio(args.folder, args.channels)
        locator = RingLocator(positions[channel_indices(args.channels)], profile["calibration"])
        full, balanced = inputs_for_interval(rate, tracks, (args.start, args.end))
        observed = balanced if args.method.startswith("equal_band") else full
        print(json.dumps(locator.locate(observed, full), indent=2))


if __name__ == "__main__":
    main()
