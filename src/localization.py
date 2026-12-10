"""GCC-PHAT clock calibration and three-dimensional direction estimation."""
from itertools import combinations, product

import numpy as np
from scipy.fft import next_fast_len
from scipy.optimize import least_squares
from scipy.signal import find_peaks

from src.common import fingerprint, load_tracks, read_json, save_json

SOUND_SPEED_MPS = 343
MIN_PEAK_MARGIN = .05


def correlation(first, second, rate, max_delay):
    size = next_fast_len(len(first) + len(second))
    window = np.hanning(len(first))
    a = np.fft.rfft((first - first.mean()) * window, size)
    b = np.fft.rfft((second - second.mean()) * window, size)
    cross = a * b.conj()
    frequencies = np.fft.rfftfreq(size, 1 / rate)
    mask = (frequencies >= 150) & (frequencies <= min(8000, rate * .45))
    cross = cross / np.maximum(abs(cross), 1e-12) * mask
    interpolation = 8
    values = np.fft.irfft(cross, size * interpolation)
    limit = min(int(np.ceil(max_delay * rate * interpolation)), len(values) // 2 - 1)
    values = np.concatenate((values[-limit:], values[:limit + 1]))
    lags = np.arange(-limit, limit + 1) / (rate * interpolation)
    return lags, values


def calibration(files, start, end, distances, output, *, packet_samples=0, second_interval=None):
    rate, tracks = load_tracks(files)
    result = fit_clock(tracks, rate, start, end, distances, packet_samples=packet_samples)
    if second_interval is not None:
        right_start, right_end = second_interval
        if right_start <= end or not packet_samples:
            raise ValueError("Two-anchor calibration requires separated intervals and a configured packet size")
        right = fit_clock(tracks, rate, right_start, right_end, distances, packet_samples=packet_samples)
        first_mid, last_mid = (start + end) / 2, (right_start + right_end) / 2
        period = packet_samples / rate
        for left_row, right_row in zip(result["channels"], right["channels"]):
            first = left_row["offset_seconds"] + first_mid * left_row["drift"]
            last = right_row["offset_seconds"] + last_mid * right_row["drift"]
            # Both local slopes must identify the same whole-block branch.
            predictions = first + (last_mid - first_mid) * np.array([left_row["drift"], right_row["drift"]])
            blocks = np.rint((predictions - last) / period)
            if blocks[0] != blocks[1] or np.max(abs(last + blocks * period - predictions)) > .35 * period:
                raise ValueError("Clock estimates disagree between calibration anchors")
            slope = (last + blocks[0] * period - first) / (last_mid - first_mid)
            left_row.update(offset_seconds=float(first - first_mid * slope), drift=float(slope))
        result.update(second_interval=list(second_interval), analysis_bounds=[end, right_start],
                      packet_samples=packet_samples)
    result["fingerprints"] = [fingerprint(p) for p in files]
    save_json(output, result)
    return result


def unwrap_packet_delays(times, delays, period):
    # Consecutive 100 ms frames resolve oscillator drift within half a block.
    dt = np.diff(times)
    adjacent = dt < .15
    if adjacent.sum() < 5:
        raise ValueError("Too few consecutive calibration frames")
    steps = np.diff(delays)[adjacent]
    steps -= period * np.rint(steps / period)
    slope = np.median(steps / dt[adjacent])
    residual = delays - slope * times
    # Circular mean ignores whole-block differences without accumulating a bad lag.
    phase = np.mean(np.exp(2j * np.pi * residual / period))
    if abs(phase) < .6:
        raise ValueError("Inconsistent packet phase during calibration")
    origin = np.angle(phase) * period / (2 * np.pi)
    origin += period * np.rint((np.median(residual) - origin) / period)
    blocks = np.rint((residual - origin) / period)
    return delays - period * blocks


def fit_clock(tracks, rate, start, end, distances, *, packet_samples=0):
    if isinstance(packet_samples, bool) or not isinstance(packet_samples, int) or packet_samples < 0:
        raise ValueError("clock_jump_samples must be a nonnegative integer")
    if len(tracks) not in (3, 4) or len(distances) != len(tracks) or not np.isfinite(distances).all() or min(distances) <= 0:
        raise ValueError("Use three or four tracks with one finite positive calibration distance per track")
    if start < 0 or end <= start or end > min(map(len, tracks)) / rate:
        raise ValueError("Calibration interval is outside the recordings")
    if end - start < 4:
        raise ValueError("Use at least 4 seconds of calibration audio")
    rows = []
    for channel in range(1, len(tracks)):
        times, delays = [], []
        # Short windows keep independent USB clock drift from smearing the peak.
        for time in np.arange(start, end - .1, .1):
            begin, stop = round(time * rate), round((time + .1) * rate)
            a, b = tracks[channel][begin:stop], tracks[0][begin:stop]
            if min(np.sqrt(np.mean(a*a)), np.sqrt(np.mean(b*b))) < 1e-5:
                continue
            lags, values = correlation(a, b, rate, .2)
            peak = int(np.argmax(values))
            if peak in (0, len(values) - 1):
                continue
            times.append(time + .05)
            delays.append(lags[peak] - (distances[channel] - distances[0]) / SOUND_SPEED_MPS)
        if len(times) < 6:
            raise ValueError("Too few usable calibration windows. Use a continuous broadband source.")
        times, delays = np.asarray(times), np.asarray(delays)
        if packet_samples:
            delays = unwrap_packet_delays(times, delays, packet_samples / rate)
        slope, offset = np.polyfit(times, delays, 1)
        for _ in range(3):
            residuals = delays - (offset + slope * times)
            keep = abs(residuals - np.median(residuals)) <= max(3 * np.median(abs(residuals)), .00005)
            if keep.sum() < 6:
                raise ValueError("Unstable calibration")
            slope, offset = np.polyfit(times[keep], delays[keep], 1)
        # Evaluate every usable window, including rejected outliers.
        error = float(np.percentile(abs(delays - (offset + slope * times)), 95))
        if error > .0001 or abs(slope) > .002:
            label = "ABCD"[channel]
            raise ValueError(f"{label} 與 A 的錄音時間校準不穩（殘差 {error * 1000:.3f} ms）。"
                             "請將喇叭固定在校準位置持續播放沙沙聲，重新錄音。")
        rows.append(dict(offset_seconds=float(offset), drift=float(slope), residual_p95_seconds=error))
    result = dict(schema=1, sample_rate=rate,
                  interval=[start, end], channels=[dict(offset_seconds=0., drift=0.), *rows])
    return result


def source_vectors(azimuths, elevations):
    azimuth, elevation = np.meshgrid(np.deg2rad(azimuths), np.deg2rad(elevations))
    horizontal = np.cos(elevation)
    # Array axes: X right, Y forward, Z up. Forward=0, left positive.
    return np.stack((-np.sin(azimuth) * horizontal, np.cos(azimuth) * horizontal,
                     np.sin(elevation)), axis=-1)


def direction_scores(vectors, baselines, correlations):
    scores = np.zeros(vectors.shape[:-1])
    for baseline, (lags, values) in zip(baselines, correlations):
        expected = -(vectors @ baseline) / SOUND_SPEED_MPS
        scores += np.interp(expected, lags, values)
    return scores


def planar_wavefront(centered, pairs, correlations, rate, angle, elevation):
    """Fit spherical propagation to four coplanar capsules when curvature is resolved."""
    observed = np.array([lags[np.argmax(values)] * rate for lags, values in correlations])
    first, second = np.array(pairs).T
    radius_sq = np.sum(centered[:, :2] ** 2, axis=1)
    aperture = np.sqrt(radius_sq.max())
    # Search sources outside the array. Inverse distance zero is a plane wave.
    def residual(parameters):
        bearing, horizontal, inverse_distance = parameters
        projection = horizontal * (centered[:, 1] * np.cos(bearing)
                                   - centered[:, 0] * np.sin(bearing))
        numerator = inverse_distance * radius_sq - 2 * projection
        relative_path = numerator / (1 + np.sqrt(np.maximum(0, 1 + inverse_distance * numerator)))
        return (relative_path[first] - relative_path[second]) * rate / SOUND_SPEED_MPS - observed

    initial = [np.deg2rad(angle), np.cos(np.deg2rad(elevation)), 0.]
    solution = least_squares(residual, initial, bounds=([-np.inf, 0, 0], [np.inf, 1, 1 / aperture]))
    error = float(np.max(abs(solution.fun)))
    far_rms = np.sqrt(np.mean(residual(initial) ** 2))
    near_rms = np.sqrt(np.mean(solution.fun ** 2))
    if not solution.success or error > max(2, rate * .000075) or near_rms > 2 or far_rms - near_rms < .5:
        return None
    bearing, horizontal, _ = solution.x
    if horizontal < .05 or abs(wrap_degrees(np.rad2deg(bearing) - angle)) >= 20:
        return None
    return round(float(wrap_degrees(np.rad2deg(bearing))), 1), round(float(np.rad2deg(np.arccos(horizontal))), 1)


def wrap_degrees(angle):
    return (angle + 180) % 360 - 180


def pair_peaks(frames, pairs, rate, max_delay):
    """Reuse microphone spectra and interpolate each band-limited GCC peak locally."""
    data = np.asarray(frames)
    size = next_fast_len(2 * data.shape[1])
    spectra = np.fft.rfft((data - data.mean(axis=1, keepdims=True)) * np.hanning(data.shape[1]), size)
    frequencies = np.fft.rfftfreq(size, 1 / rate)
    band = (frequencies >= 150) & (frequencies <= min(8000, rate * .45))
    limit = min(round(max_delay * rate), (size - 1) // 2)
    for i, j in pairs:
        cross = spectra[i] * spectra[j].conj()
        values = np.fft.irfft(band * cross / np.maximum(abs(cross), 1e-12), n=size)
        region = np.concatenate((values[-limit:], values[:limit + 1]))
        index = int(np.argmax(region))
        lag = float(index - limit)
        if 0 < index < len(region) - 1:
            left, peak, right = region[index - 1:index + 2]
            curvature = 2 * peak - left - right
            if curvature > 0:
                lag += .5 * (right - left) / curvature
        yield lag, float(region[index])


def packet_shifts(context, rate, packet_samples, pairs, limits):
    """Infer relative whole-block shifts using the strongest connected set of pairs."""
    edges = []
    for (i, j), physical, (lag, strength) in zip(pairs, limits, pair_peaks(context, pairs, rate, .1)):
        shift = round(lag / packet_samples) * packet_samples
        if abs(lag - shift) <= physical * rate + max(2, .0001 * rate):
            edges.append((strength, i, j, shift))
    edges.sort(reverse=True)
    shifts = {0: 0}
    while len(shifts) < len(context):
        for _, i, j, delta in edges:
            if i in shifts and j not in shifts:
                shifts[j] = shifts[i] - delta
                break
            if j in shifts and i not in shifts:
                shifts[i] = shifts[j] + delta
                break
        else:
            raise ValueError("No connected set of physically consistent packet delays")
    return [shifts[i] for i in range(len(context))]


def verified_pair_delays(frames, pairs, limits, rate, *, calibration_delays=None):
    """Find mutually consistent GCC peaks, allowing a comparable secondary peak."""
    channel_count = len(frames)
    tolerance = max(2, rate * .0001) if channel_count == 4 else 2
    physical = np.asarray(limits) * rate
    triangles = np.array([(pairs.index((i, j)), pairs.index((j, k)), pairs.index((i, k)))
                          for i, j, k in combinations(range(channel_count), 3)])

    def valid(rows):
        excess = abs(rows) - physical
        closed = abs(rows[..., triangles[:, 0]] + rows[..., triangles[:, 1]]
                     - rows[..., triangles[:, 2]]) <= 2
        matches = (np.all(excess <= tolerance, axis=-1)
                   & (np.count_nonzero(excess > 2, axis=-1) <= int(channel_count == 4))
                   & np.all(closed, axis=-1))
        if calibration_delays is not None:
            matches &= np.all(abs(rows - calibration_delays) <= rate * .000075, axis=-1)
        return matches

    strongest = np.array([lag for lag, _ in pair_peaks(frames, pairs, rate, .02)])
    if valid(strongest):
        return strongest
    options = []
    for index, ((i, j), limit) in enumerate(zip(pairs, physical)):
        lags, values = correlation(frames[i], frames[j], rate, .02)
        best = values.max()
        supported, _ = find_peaks(values, height=(.7 if calibration_delays is not None else .75) * best)
        supported = supported[np.abs(lags[supported] * rate) <= limit + tolerance]
        if calibration_delays is not None:
            supported = supported[abs(lags[supported] * rate - calibration_delays[index]) <= rate * .000075]
        if not len(supported):
            return None
        selected = supported[np.argsort(values[supported])[-3:]]
        options.append(list(zip(lags[selected] * rate, values[selected] / best)))
    candidates = np.asarray(list(product(*options)))
    usable = valid(candidates[:, :, 0])
    if not np.any(usable):
        return None
    candidates = candidates[usable]
    return candidates[np.argmax(candidates[:, :, 1].sum(axis=1)), :, 0]


def align_tracks(tracks, rate, clock, start, end, *, starts=None, positions=None, packet_samples=0, live_window=False,
                 calibration_distances_m=None):
    """Apply clock drift and optionally recover measured whole-packet timing jumps."""
    starts = [0] * len(tracks) if starts is None else starts
    times = np.arange(round(start * rate), round(end * rate)) / rate
    if not len(times) or len(clock["channels"]) != len(tracks):
        raise ValueError("Invalid synchronization window or channel count")

    def sample(channel, target_times, shift=0):
        row = clock["channels"][channel]
        indices = (target_times + row["offset_seconds"] + row["drift"] * target_times) * rate
        indices += shift - starts[channel]
        track = tracks[channel]
        if not len(track) or indices.min() < 0 or indices.max() >= len(track) - 1:
            raise ValueError("Requested interval extends past the corrected audio")
        left = np.floor(indices).astype(np.int64)
        weight = indices - left
        return track[left] * (1 - weight) + track[left + 1] * weight

    aligned = [sample(index, times) for index in range(len(tracks))]
    if packet_samples == 0:
        return aligned, None
    if isinstance(packet_samples, bool) or not isinstance(packet_samples, int) or packet_samples <= 0:
        raise ValueError("clock_jump_samples must be a positive integer or zero")
    positions = validate_positions(positions, len(tracks))
    pairs = list(combinations(range(len(tracks)), 2))
    limits = [np.linalg.norm(positions[i] - positions[j]) / SOUND_SPEED_MPS for i, j in pairs]
    lag_tolerance = max(2, rate * .0001) if len(tracks) == 4 else 2
    calibration_delays = None
    if calibration_distances_m is not None:
        calibration_delays = np.array([
            (calibration_distances_m[i] - calibration_distances_m[j]) * rate / SOUND_SPEED_MPS
            for i, j in pairs
        ])
    # Long baselines can span half a block through acoustic travel alone.
    # Estimate block shifts from shorter pairs and still verify every pair afterwards.
    short_baselines = [(pair, limit) for pair, limit in zip(pairs, limits)
                       if 2 * (limit * rate + lag_tolerance) < packet_samples]
    connected = {0}
    for _ in range(len(tracks) - 1):
        for (i, j), _ in short_baselines:
            if i in connected or j in connected:
                connected.update((i, j))
    if len(connected) < len(tracks):
        raise ValueError("Array is too large to distinguish packet jumps from acoustic delays")
    sync_pairs, sync_limits = zip(*short_baselines)
    frame_size = round(.1 * rate)
    valid, total, corrections = 0, 0, []
    for begin in range(0, len(times) - frame_size + 1, frame_size):
        stop = begin + frame_size
        frame_times = times[begin:stop]
        center = (frame_times[0] + frame_times[-1]) / 2
        context_times = np.arange(round((center - .15) * rate), round((center + .15) * rate)) / rate
        total += 1
        shifts = [0]
        try:
            context = [sample(index, context_times) for index in range(len(tracks))]
            shifts = packet_shifts(context, rate, packet_samples, sync_pairs, sync_limits)
            frames = [sample(index, frame_times, shift) for index, shift in enumerate(shifts)]
            delays = None
            if min(np.sqrt(np.mean(frame * frame)) for frame in frames) >= 1e-5:
                delays = verified_pair_delays(frames, pairs, limits, rate, calibration_delays=calibration_delays)
        except ValueError:
            delays = None
        usable = delays is not None
        correction = dict(start_seconds=round(float(frame_times[0]), 4),
                          shifts_samples=shifts, usable=usable)
        if usable:
            correction["pair_delays_samples"] = delays.tolist()
        corrections.append(correction)
        if usable:
            valid += 1
            for index, frame in enumerate(frames):
                aligned[index][begin:stop] = frame
        else:
            # Preserve the reference channel for the existing speaker recognizer.
            # Direction estimation skips frames containing a silent channel.
            for track in aligned[1:]:
                track[begin:stop] = 0
    for track in aligned[1:]:
        track[total * frame_size:] = 0
    if live_window and total >= 5:
        recent = 0
        for correction in reversed(corrections):
            if not correction["usable"]:
                break
            recent += 1
        if not any(row["usable"] for row in corrections[-3:]):
            raise ValueError("No recent synchronized audio")
        if recent >= 5 and valid / total < .7:
            # After a gap, use only the freshly reacquired half-second or longer.
            for track in aligned[1:]:
                track[:(total - recent) * frame_size] = 0
            return aligned, dict(packet_samples=packet_samples, valid_frames=valid, total_frames=total,
                                 trailing_frames_used=recent, corrections=corrections)
    if not total or valid / total < .7:
        raise ValueError(f"同步補償後仍有過多片段無法驗證（{valid}/{total}），請重新校準。")
    return aligned, dict(packet_samples=packet_samples, valid_frames=valid,
                         total_frames=total, corrections=corrections)


def refine_stationary_clock(tracks, rate, clock, start, end, distances, packet_samples):
    """Measure residual clock error on drift-corrected stationary-source frames."""
    pairs = list(combinations(range(len(tracks)), 2))
    incidence = np.eye(len(tracks))
    design = np.array([incidence[i, 1:] - incidence[j, 1:] for i, j in pairs])
    expected = np.array([(distances[i] - distances[j]) / SOUND_SPEED_MPS for i, j in pairs])
    times, offsets = [], []
    for time in np.arange(start, end - .1, .1):
        frames, _ = align_tracks(tracks, rate, clock, time, time + .1)
        peaks = np.array([lag for lag, _ in pair_peaks(frames, pairs, rate, .1)])
        residual = peaks - expected * rate
        residual -= packet_samples * np.rint(residual / packet_samples)
        # Discard incoherent pairs before solving for the relative device offsets.
        good = abs(residual) < rate * .00015
        if good.sum() < len(pairs) - 1 or np.linalg.matrix_rank(design[good]) < len(tracks) - 1:
            continue
        shift = np.linalg.lstsq(design[good], residual[good], rcond=None)[0]
        if np.max(abs(design[good] @ shift - residual[good])) <= 2:
            times.append(time + .05)
            offsets.append(shift)
    if len(times) < .7 * (end - start) / .1 or np.ptp(times) < .75 * (end-start):
        raise ValueError("Too few coherent calibration frames")
    slopes, intercepts = np.polyfit(times, offsets, 1)
    for row, slope, intercept in zip(clock["channels"][1:], slopes, intercepts):
        scale = (1 + row["drift"]) / rate
        row["drift"] += slope * scale
        row["offset_seconds"] += intercept * scale
    return clock


def validated_packet_clock(tracks, rate, duration, distances, positions, packet_samples):
    """Choose a startup fit using independent stationary audio at the end of calibration."""
    check_end = duration - .25
    check_start = check_end - .8
    fit_end = check_start - .2
    candidates = []
    errors = []
    pairs = list(combinations(range(len(tracks)), 2))
    for length in (12, 6, 4.1):
        start = max(.3, fit_end - length)
        if fit_end - start < 4:
            continue
        try:
            clock = fit_clock(tracks, rate, start, fit_end, distances, packet_samples=packet_samples)
            try:
                clock = refine_stationary_clock(tracks, rate, clock, start, fit_end, distances, packet_samples)
            except ValueError:
                # A base fit can still pass the independent stationary check.
                pass
            _, sync = align_tracks(tracks, rate, clock, check_start, check_end,
                                   positions=positions, packet_samples=packet_samples, calibration_distances_m=distances)
            expected = np.array([(distances[i] - distances[j]) * rate / SOUND_SPEED_MPS for i, j in pairs])
            residuals = [error for row in sync["corrections"] if row["usable"]
                         for error in abs(np.asarray(row["pair_delays_samples"]) - expected)]
            if residuals:
                score = float(np.percentile(residuals, 95))
                clock["validation"] = dict(interval=[check_start, check_end], residual_p95_samples=score)
                candidates.append((score, clock))
        except ValueError as error:
            errors.append(str(error))
    if candidates:
        score, clock = min(candidates, key=lambda item: item[0])
        if score / rate <= .00005:
            return clock
        errors.append(f"holdout residual {score / rate * 1e6:.1f} us exceeds 50 us")
    raise ValueError("Stationary calibration check failed: " + " / ".join(errors))


def direction(audio, rate, positions):
    positions = validate_positions(positions, len(audio))
    pairs = list(combinations(range(len(audio)), 2))
    baselines = [positions[i] - positions[j] for i, j in pairs]
    limits = [np.linalg.norm(baseline) / SOUND_SPEED_MPS for baseline in baselines]
    correlations = []
    invalid_delays = np.zeros(len(pairs), dtype=int)
    frame_size = round(.1 * rate)
    windows = 0
    for begin in range(0, min(map(len, audio)) - frame_size + 1, frame_size):
        segments = [track[begin:begin + frame_size] for track in audio]
        if min(np.sqrt(np.mean(x*x)) for x in segments) < 1e-5:
            continue
        for index, ((i, j), limit) in enumerate(zip(pairs, limits)):
            lags, values = correlation(segments[i], segments[j], rate, max(limit, .02))
            physical = abs(lags) <= limit + 1 / rate
            peak = int(np.argmax(values))
            # A dominant peak beyond the maximum acoustic delay indicates
            # inconsistent channel timing or dominant reflected sound.
            invalid_delays[index] += not physical[peak] and values[peak] > 2 * max(np.max(values[physical]), 1e-12)
            if windows:
                correlations[index][1][:] += values
            else:
                correlations.append((lags, values))
        windows += 1
    if not windows:
        return dict(status="no_signal", azimuth_deg=None, elevation_deg=None,
                    absolute_elevation_deg=None)
    if np.count_nonzero(invalid_delays >= max(2, np.ceil(windows / 2))) >= 2:
        return dict(status="error", azimuth_deg=None, elevation_deg=None,
                    absolute_elevation_deg=None, windows=windows,
                    reason="錄音的時間差超出麥克風間距允許的範圍，可能有時間跳變或強反射。請重新錄音。")

    centered = positions - positions.mean(axis=0)
    _, singular_values, axes = np.linalg.svd(centered, full_matrices=False)
    # Use the same numerical rank tolerance as validate_positions.
    planar = singular_values[-1] <= singular_values[0] * max(centered.shape) * np.finfo(float).eps
    normal = axes[-1] if planar else None
    horizontal_plane = planar and np.allclose(normal[:2], 0, rtol=0, atol=1e-12)
    min_elevation = 0 if horizontal_plane else -90
    azimuths = np.arange(-180, 180)
    elevations = np.arange(min_elevation, 91, 2)
    scores = direction_scores(source_vectors(azimuths, elevations), baselines, correlations)
    row, column = np.unravel_index(np.argmax(scores), scores.shape)
    if scores[row, column] <= 0:
        return dict(status="no_signal", azimuth_deg=None, elevation_deg=None,
                    absolute_elevation_deg=None)

    fine_azimuths = azimuths[column] + np.arange(-10, 11) / 10
    fine_elevations = np.clip(elevations[row] + np.arange(-20, 21) / 10, min_elevation, 90)
    vectors = source_vectors(fine_azimuths, fine_elevations)
    refined = direction_scores(vectors, baselines, correlations)
    row, column = np.unravel_index(np.argmax(refined), refined.shape)
    angle = round(float(wrap_degrees(fine_azimuths[column])), 1)
    elevation = float(fine_elevations[row])
    peak = refined[row, column]
    competitor = np.max(scores[:, abs(wrap_degrees(azimuths - angle)) >= 20])
    margin = float((peak - competitor) / peak)

    azimuth_unique = abs(elevation) < 90
    signed_elevation = elevation
    absolute_elevation = abs(elevation)
    if planar:
        # Mirroring a direction about the microphone plane preserves every delay.
        vector = vectors[row, column]
        reflected = vector - 2 * (vector @ normal) * normal
        reflected_angle = np.rad2deg(np.arctan2(-reflected[0], reflected[1]))
        reflected_elevation = np.rad2deg(np.arcsin(np.clip(reflected[2], -1, 1)))
        azimuth_unique &= abs(reflected_elevation) < 90 and abs(wrap_degrees(reflected_angle - angle)) <= .1
        if abs(elevation - reflected_elevation) > .1:
            signed_elevation = None
        if abs(abs(elevation) - abs(reflected_elevation)) > .1:
            absolute_elevation = None
    model = "plane"
    if horizontal_plane and len(positions) == 4 and azimuth_unique and margin >= MIN_PEAK_MARGIN:
        near = planar_wavefront(centered, pairs, correlations, rate, angle, elevation)
        if near is not None:
            angle, absolute_elevation = near
            signed_elevation = None if absolute_elevation else 0.
            model = "spherical"
    reliable = azimuth_unique and margin >= MIN_PEAK_MARGIN
    return dict(status="ok" if reliable else "ambiguous",
                azimuth_deg=angle if reliable else None,
                elevation_deg=signed_elevation if reliable else None,
                absolute_elevation_deg=absolute_elevation if reliable else None,
                best_candidate_azimuth_deg=angle, peak_margin=margin, windows=windows, wavefront=model)


def validate_positions(positions, count, *, require_xyz=False):
    positions = np.asarray(positions, dtype=float)
    dimensions = (3,) if require_xyz else (2, 3)
    if count not in (3, 4) or positions.ndim != 2 or positions.shape[1] not in dimensions or len(positions) < count:
        raise ValueError("Provide one [x, y, z] coordinate per active microphone")
    positions = positions[:count]
    if not np.isfinite(positions).all() or len(np.unique(positions, axis=0)) != count:
        raise ValueError("Microphone coordinates must be finite and distinct")
    if np.linalg.matrix_rank(positions - positions.mean(axis=0)) < 2:
        raise ValueError("Use non-collinear microphone positions")
    if positions.shape[1] == 2:
        positions = np.pad(positions, ((0, 0), (0, 1)))
    return positions


def robot_base_mm_to_local_m(points):
    # RobotBase X forward, Y left, Z up. The estimator uses X right, Y forward, Z up.
    return points[..., [1, 0, 2]] * [-.001, .001, .001]


def array_measurement_origin(config):
    key = "robot_base_array_origin_mm" if "robot_base_positions_mm" in config else "array_origin_m"
    value = config.get(key)
    if value is None:
        return None
    origin = np.asarray(value, dtype=float)
    if origin.shape != (3,) or not np.isfinite(origin).all():
        raise ValueError(f"Fill in {key} with the measured [x, y, z] of the array origin")
    return origin


def measured_positions(config, count):
    if config.get("geometry_measured") is not True:
        raise ValueError("Measure microphone coordinates and set geometry_measured=true first")
    robot_base = "robot_base_positions_mm" in config
    points_key = "robot_base_positions_mm" if robot_base else "positions_m"
    points = validate_positions(config.get(points_key), count, require_xyz=robot_base)
    origin = array_measurement_origin(config)
    if origin is not None:
        points = points - origin
    return robot_base_mm_to_local_m(points) if robot_base else points


def calibration_distances(config, positions, legacy_distances=None):
    robot_base = "robot_base_positions_mm" in config
    source_key = "robot_base_calibration_source_mm" if robot_base else "calibration_source_m"
    if source_key in config:
        source = np.asarray(config[source_key], dtype=float)
        if source.shape != (3,) or not np.isfinite(source).all():
            raise ValueError(f"Fill in {source_key} with the measured [x, y, z] of the calibration speaker")
        origin = array_measurement_origin(config)
        if origin is not None:
            source = source - origin
        if robot_base:
            source = robot_base_mm_to_local_m(source)
        distances = np.linalg.norm(positions - source, axis=1)
    elif legacy_distances is not None:
        distances = np.asarray(legacy_distances[:len(positions)], dtype=float)
    else:
        raise ValueError(f"Provide {source_key} in the array JSON or explicit calibration distances")
    if distances.shape != (len(positions),) or not np.isfinite(distances).all() or np.any(distances <= 0):
        raise ValueError("Calibration requires one finite positive distance per active microphone")
    return distances.tolist()


def robot_frame(config, positions, *, use_array_origin=False):
    if "robot_base_positions_mm" in config:
        measurement_origin = array_measurement_origin(config)
        if use_array_origin and measurement_origin is not None:
            return dict(array_origin_m=(measurement_origin / 1000).tolist(), yaw_offset_deg=0)
        center = positions.mean(axis=0)
        origin = center[[1, 0, 2]] * [1, -1, 1]
        if measurement_origin is not None:
            origin += measurement_origin / 1000
        return dict(array_origin_m=origin.tolist(), yaw_offset_deg=0)
    frame = config.get("robot_frame")
    if frame is None:
        return None
    if not isinstance(frame, dict):
        raise ValueError("robot_frame must contain array_origin_m and yaw_offset_deg")
    coordinates, yaw = frame.get("array_origin_m"), frame.get("yaw_offset_deg")
    if yaw is None and (coordinates is None or coordinates == [None, None, None]):
        return None
    origin = np.asarray(coordinates, dtype=float)
    if origin.shape != (3,) or not np.isfinite(origin).all():
        raise ValueError("Fill in robot_frame.array_origin_m with the measured [x, y, z] of the array origin")
    if isinstance(yaw, bool) or not isinstance(yaw, (float, int)) or not -180 <= yaw <= 180:
        raise ValueError("Fill in robot_frame.yaw_offset_deg between -180 and 180 degrees")
    return dict(array_origin_m=origin.tolist(), yaw_offset_deg=yaw)


def in_robot_frame(result, frame):
    if frame is None:
        return result
    angle = result["azimuth_deg"]
    return dict(result, robot_yaw_deg=None if angle is None else round(wrap_degrees(angle + frame["yaw_offset_deg"]), 2),
                robot_ray_origin_m=frame["array_origin_m"])


def locate(files, config_path, calibration_path, start, end):
    rate, tracks = load_tracks(files)
    config = read_json(config_path)
    positions = measured_positions(config, len(tracks))
    frame = robot_frame(config, positions)
    clock = read_json(calibration_path)
    if len(clock["channels"]) != len(tracks) or clock["sample_rate"] != rate:
        raise ValueError("Calibration microphone count or sample rate mismatch")
    if clock["fingerprints"] != [fingerprint(p) for p in files]:
        raise ValueError("Calibration belongs to another recording. Calibrate this continuous recording first.")
    if start < 0 or end <= start:
        raise ValueError("Invalid analysis interval")
    if "analysis_bounds" in clock:
        low, high = clock["analysis_bounds"]
        if start < low or end > high or config.get("clock_jump_samples", 0) != clock["packet_samples"]:
            raise ValueError("Use the interval between calibration anchors and the original packet size")
    elif start < clock["interval"][0] or end > clock["interval"][1] + config.get("max_extrapolation_seconds", 30):
        raise ValueError("Analysis is too far from calibration. Use a longer calibration or a nearer segment.")
    aligned, sync = align_tracks(tracks, rate, clock, start, end, positions=positions,
                                packet_samples=config.get("clock_jump_samples", 0))
    result = direction(aligned, rate, positions)
    if sync is not None:
        result["synchronization"] = sync
    return in_robot_frame(result, frame)
