"""Replay a fixed-source session through the production synchronizer and estimator."""
import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.common import ROOT, fingerprint, load_tracks, read_json, save_json
from src.localization import (align_tracks, calibration, calibration_distances, direction, fit_clock,
                              measured_positions, robot_base_mm_to_local_m, validated_packet_clock, wrap_degrees)
from src.live import aligned_window


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--record-devices", type=int, nargs=4, metavar=("A","B","C","D"),
                        help="record a guided 40 s trial from four verified WASAPI indices")
    parser.add_argument("--geometry", type=Path, help="array JSON used for this recording")
    parser.add_argument("--calibration", nargs=2, type=float, default=[9, 15])
    parser.add_argument("--seconds", type=float, default=8, help="holdout duration after calibration")
    parser.add_argument("--live", action="store_true", help="replay actual 15 s startup and rolling 1.5 s windows")
    parser.add_argument("--clock", type=Path, help="score a saved two-anchor clock on its enclosed holdout")
    parser.add_argument("--trial-angle", type=float, help="score 19-29 s against a separately measured bearing; anchors at 9-15 and 32-38 s")
    args = parser.parse_args()
    if sum((args.live, args.clock is not None, args.trial_angle is not None)) > 1:
        parser.error("Select one replay mode")
    if args.record_devices:
        if args.folder or args.trial_angle is None or not np.isfinite(args.trial_angle):
            parser.error("Recording requires --trial-angle and creates a new recording folder")
        from src.capture import capture_to_directory
        from shutil import copyfile
        geometry_file = args.geometry or ROOT / "config/array.json"
        geometry = read_json(geometry_file)
        calibration_distances(geometry, measured_positions(geometry, 4))
        cues = [(0, "固定在校準點，保持播放"), (15, "移到測試點，19 秒前放好"),
                (29, "移回原校準點，32 秒前放好")]
        def cue(elapsed):
            if cues and elapsed >= cues[0][0]:
                _, message = cues.pop(0)
                print(message, flush=True)
        print("請先確認四個裝置編號與孔位，手機從頭播放連續測試音後按 Enter。", flush=True)
        input()
        args.folder, summary = capture_to_directory(args.record_devices, 40, exclusive=True,
                                                   samplerate=48000, on_progress=cue)
        print(args.folder, flush=True)
        copyfile(geometry_file, args.folder / "array.json")
        args.geometry = args.folder / "array.json"
        if summary["needs_review"] or summary["stream_errors"]:
            parser.exit(1, "錄音有靜音、削波、長度或串流問題，請查看 summary.json。\n")
    elif args.folder is None:
        parser.error("Provide an existing run folder or --record-devices")
    path = args.geometry or args.folder / "array.json"
    geometry = read_json(path)
    rate, tracks = load_tracks([args.folder / f"{label}.wav" for label in "ABCD"])
    positions = measured_positions(geometry, 4)
    distances = calibration_distances(geometry, positions)
    if "robot_base_positions_mm" in geometry:
        source = robot_base_mm_to_local_m(np.array(geometry["robot_base_calibration_source_mm"]))
    else:
        source = np.array(geometry["calibration_source_m"])
    source = source - positions.mean(axis=0)
    truth = np.degrees(np.arctan2(-source[0], source[1]))
    start, end = args.calibration
    packet = geometry.get("clock_jump_samples", 256)
    if args.trial_angle is not None:
        if not np.isfinite(args.trial_angle):
            parser.error("--trial-angle must be finite")
        files = [args.folder / f"{label}.wav" for label in "ABCD"]
        with TemporaryDirectory() as temp:
            clock = calibration(files, 9, 15, distances, Path(temp)/"clock.json",
                                packet_samples=packet, second_interval=(32, 38))
        truth = args.trial_angle
    elif args.clock:
        if args.live:
            parser.error("--clock is for offline replay")
        clock = read_json(args.clock)
        if clock["fingerprints"] != [fingerprint(args.folder / f"{label}.wav") for label in "ABCD"]:
            parser.error("Calibration belongs to another recording")
        end, right_start = clock["analysis_bounds"]
        args.seconds = right_start - end
        if clock["packet_samples"] != packet:
            parser.error("Packet size differs from calibration")
    elif args.live:
        clock = validated_packet_clock(tracks, rate, end, distances, positions, packet)
        print("fit and validation:", clock["interval"], clock["validation"])
    else:
        clock = fit_clock(tracks, rate, start, end, distances, packet_samples=geometry.get("clock_jump_samples", 256))
    errors = []
    predictions = []
    count = 0
    stop = min(end + args.seconds, min(map(len, tracks)) / rate - .15)
    times = np.arange(19, 29, .5) if args.trial_angle is not None else np.arange(end + .5, stop - .5 + 1e-8, .5)
    for t in times:
        if args.live and t + .5 < end + 2:
            continue
        count += 1
        row = dict(start_s=float(t), azimuth_deg=None)
        predictions.append(row)
        try:
            if args.live:
                # Only samples available by the end of this tick may be used.
                snapshots = [(0, track[:round((t+.5)*rate)]) for track in tracks]
                result = aligned_window(snapshots, clock, rate, 1.5, positions=positions, packet_samples=packet)
                if result is None:
                    continue
                event_end, audio = result
                if event_end - 1.5 < end:
                    continue
            else:
                audio, _ = align_tracks(tracks, rate, clock, t, t+.5, positions=positions,
                                    packet_samples=geometry.get("clock_jump_samples", 256))
            result = direction(audio, rate, positions)
            row.update(status=result["status"], azimuth_deg=result["azimuth_deg"])
            if result["status"] == "ok":
                errors.append(abs(wrap_degrees(result["azimuth_deg"] - truth)))
                if args.trial_angle is not None:
                    print(f"{t:.1f}s: {result['azimuth_deg']:.1f} deg")
        except ValueError as exc:
            row.update(status="rejected", reason=str(exc))
            print(f"{t:.1f}s rejected: {exc}")
    if args.record_devices:
        save_json(args.folder / "trial_result.json", dict(expected_deg=truth, windows=predictions,
                  accepted=len(errors), total=count, median_p95_max_deg=np.percentile(errors, [50,95,100]).tolist() if errors else None,
                  calibration=clock))
    print(f"accepted={len(errors)}/{count}, nominal={truth:.2f} deg")
    if errors:
        print("median/p95/max deg:", np.round(np.percentile(errors, [50, 95, 100]), 2))


if __name__ == "__main__":
    main()
