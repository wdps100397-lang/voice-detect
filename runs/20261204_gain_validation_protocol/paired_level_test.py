
"""Capture or replay one fixed-position MI-305 gain comparison."""
import argparse
from datetime import datetime
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from src.common import load_tracks, read_json, save_json

PLAN = read_json(HERE / "protocol.json")
RATE = PLAN["sample_rate_hz"]
LABELS = PLAN["channel_order"]
ANGLES = [item["angle_deg"] for item in PLAN["directions"]]


def inspect_inputs():
    import sounddevice as sd
    from pycaw.pycaw import AudioUtilities
    from src.audio_transport import endpoint_id
    expected = PLAN["endpoint_ids"]
    host = next(item for item in sd.query_hostapis() if item["name"] == "Windows WASAPI")
    inputs = {
        endpoint_id(index).lower(): index
        for index in host["devices"]
        if sd.query_devices(index)["max_input_channels"]
    }
    endpoints = {device.id.lower(): device for device in AudioUtilities.GetAllDevices(data_flow=1, device_state=1)}
    rows = []
    for label, suffix in zip(LABELS, expected):
        identifier = next(key for key in inputs if key.endswith("{" + suffix + "}"))
        index = inputs[identifier]
        sd.check_input_settings(device=index, samplerate=RATE, channels=1, dtype="int16",
                                extra_settings=sd.WasapiSettings(exclusive=True))
        volume = endpoints[identifier].EndpointVolume
        rows.append({"channel": label, "index": index, "volume_pct": round(100 * volume.GetMasterVolumeLevelScalar(), 1),
                     "muted": bool(volume.GetMute())})
    return rows


def analyze(folder, azimuth, output, profiles):
    import numpy as np
    from scipy.signal import sosfilt
    from src.level_localization import LevelLocator
    from src.localization import measured_positions
    from src.work_areas import WorkAreaTracker

    rate, tracks = load_tracks([folder / f"{label}.wav" for label in LABELS])
    baseline = read_json(profiles / "array_level.json")
    candidate = read_json(profiles / "array_gain_trial.json")
    positions = measured_positions(baseline, len(tracks))
    engines = {
        "original": LevelLocator(positions, rate, baseline["level_reference_dbfs"]),
        "trial": LevelLocator(positions, rate, candidate["level_reference_dbfs"]),
    }
    length = min(map(len, tracks))
    if length < PLAN["analysis_interval_s"][1] * rate:
        raise ValueError("Recording is too short for the comparison interval.")
    signal = np.array([track[:length] for track in tracks])
    filtered = sosfilt(engines["original"].band, signal)
    expected_area = next(item["expected_work_area"] for item in PLAN["directions"] if item["angle_deg"] == azimuth)
    classifier = WorkAreaTracker(update_seconds=.5)

    def analyze_interval(start, end):
        interval = slice(round(start * rate), round(end * rate))
        rms_dbfs = 10 * np.log10(np.maximum(np.mean(filtered[:, interval] ** 2, axis=1), 1e-12))
        estimates = {}
        for key, engine in engines.items():
            result = engine(signal[:, interval])
            angle = result["azimuth_deg"]
            if angle is not None:
                result["error_deg"] = round(float((angle - azimuth + 180) % 360 - 180), 2)
                result["static_work_area"] = classifier.candidate(angle) or None
            estimates[key] = result
        return {"track_time_s": [start, end], "rms_dbfs": dict(zip(LABELS, rms_dbfs.round(2).tolist())),
                "estimates": estimates}

    combined = analyze_interval(*PLAN["analysis_interval_s"])
    windows = [analyze_interval(*interval) for interval in PLAN["subwindows_s"]]
    metrics = {}
    for key in engines:
        outputs = [row["estimates"][key] for row in windows]
        errors = [row["error_deg"] for row in outputs if row["azimuth_deg"] is not None]
        metrics[key] = {
            "valid_windows": len(errors),
            "total_windows": len(outputs),
            "mean_absolute_error_deg": round(float(np.mean(np.abs(errors))), 2) if errors else None,
            "sample_sd_deg": round(float(np.std(errors, ddof=1)), 2) if len(errors) > 1 else None,
        }
    result = {
        "recording": str(folder),
        "truth_deg": azimuth,
        "expected_static_work_area": expected_area,
        "analysis_band_hz": [350, 5000],
        "combined": combined,
        "windows": windows,
        "within_take_metrics": metrics,
    }
    save_json(output, result)
    return result


def main():
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--preflight", action="store_true")
    actions.add_argument("--record", action="store_true", help="Open the four microphones immediately.")
    actions.add_argument("--replay", type=Path, metavar="FOLDER")
    parser.add_argument("--angle", type=int, choices=ANGLES)
    parser.add_argument("--output", type=Path, help="Output JSON for offline replay.")
    args = parser.parse_args()
    if args.preflight:
        print(json.dumps(inspect_inputs()))
        return
    if args.angle is None:
        parser.error("--angle is required for capture or replay.")
    if args.record:
        from shutil import copy2
        from src.capture import capture_to_directory
        inputs = inspect_inputs()
        folder = HERE / "takes" / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{args.angle:03d}"
        folder.mkdir(parents=True)
        for filename in ("array_level.json", "array_gain_trial.json"):
            copy2(HERE / filename, folder / filename)
        save_json(folder / "setup.json", {"inputs": inputs, "truth_deg": args.angle})
        print(f"RUN={folder}", flush=True)
        capture_to_directory([row["index"] for row in inputs], PLAN["capture_seconds"], True,
                             samplerate=RATE, folder=folder,
                             on_started=lambda: print("Recording", flush=True))
        result = analyze(folder, args.angle, folder / "gain_validation.json", folder)
    else:
        if args.output is None:
            parser.error("--output is required for offline replay.")
        result = analyze(args.replay, args.angle, args.output, HERE)
    print(json.dumps({"truth_deg": args.angle, "combined": result["combined"], "metrics": result["within_take_metrics"]}))


if __name__ == "__main__":
    main()
