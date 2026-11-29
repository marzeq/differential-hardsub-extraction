"""Bounded-memory extraction pipeline and event manifest."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import time
from itertools import zip_longest
from pathlib import Path

import numpy as np
from PIL import Image

try:
    import resource
except ImportError:  # Windows does not provide the Unix resource module.
    resource = None

from dhe_media import cache_segment, compatible, frame_stream, probe, video_stream
from dhe_pgs import PGSWriter
from dhe_timeline import contains, validate_exceptions
from dhe_vision import (DifferenceEngine, background_difference_ratio, background_samples,
                        clean_caption_edges, composite_region, estimate_rgba, is_monochrome_overlay,
                        mask_from_difference, MonochromeAccumulator, parse_rois)


def _peak_ram_mib(who: int) -> float | None:
    if resource is None:
        return None
    units = 1024**2 if sys.platform == "darwin" else 1024
    return resource.getrusage(who).ru_maxrss / units


def _timecode(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int(seconds % 3600 // 60)
    return f"{hours:02d}:{minutes:02d}:{seconds % 60:09.6f}"


def _save(path: Path, array: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(array).save(path)


def _diagnostic(root: Path, frame: int, clean: np.ndarray, hard: np.ndarray,
                regions: list, width: int, height: int) -> None:
    folder = root / "diagnostics" / f"frame_{frame:07d}"
    folder.mkdir(parents=True, exist_ok=True)
    raw = np.zeros((height, width), np.uint8)
    mask = np.zeros((height, width), np.uint8)
    overlay = np.zeros((height, width, 4), np.uint8)
    recon = clean.copy()
    neutral = np.full_like(clean, 100)
    for (x0, y0, x1, y1), d, m, rgba in regions:
        sl = np.s_[y0:y1, x0:x1]
        raw[sl] = d
        mask[sl] = m.astype(np.uint8) * 255
        overlay[sl] = rgba
        composite_region(recon, rgba, x0, y0)
        composite_region(neutral, rgba, x0, y0)
    _save(folder / "clean.png", clean)
    _save(folder / "hardsub.png", hard)
    _save(folder / "raw_difference.png", np.minimum(raw.astype(np.uint16)*4, 255).astype(np.uint8))
    _save(folder / "mask.png", mask)
    _save(folder / "overlay.png", overlay)
    _save(folder / "reconstructed.png", recon)
    _save(folder / "on_neutral.png", neutral)


def _comparison_start(path: Path, fps: str):
    return subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                             "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", "1920x360",
                             "-framerate", fps, "-i", "-", "-c:v", "libx264", "-crf", "20",
                             "-preset", "veryfast", str(path)], stdin=subprocess.PIPE)


def _comparison_frame(proc, clean, hard, regions):
    recon = clean.copy()
    for (x0, y0, _, _), _, _, rgba in regions:
        composite_region(recon, rgba, x0, y0)
    panels = [np.asarray(Image.fromarray(a).resize((640, 360))) for a in (clean, hard, recon)]
    proc.stdin.write(np.concatenate(panels, axis=1).tobytes())


def extract(clean_path: Path, hard_path: Path, out: Path | None, *, pgs_out: Path | None = None,
            start: float | None = None,
            duration: float | None = None, roi_spec: list | None = None,
            skip_frames: list | None = None, allow_mismatch_frames: list | None = None,
            device: str = "auto",
            threshold: int = 30, floor: int = 7, min_area: int = 80,
            min_pixels: int = 150, update_ratio: float = .15, event_ratio: float = .55,
            max_background_difference_ratio: float = .05,
            cache: bool = False, comparison: bool = False, diagnostics_every: int = 0,
            diagnostics_events: bool = False, progress_every: int = 100,
            edge_cleanup: bool = False) -> dict:
    clean_meta, hard_meta = probe(clean_path), probe(hard_path)
    width, height, fps = compatible(clean_meta, hard_meta)
    rois = parse_rois(roi_spec or [], width, height)
    if cache and duration is None:
        raise ValueError("--cache requires --duration to bound the lossless cache size")
    if not (0 <= floor <= threshold <= 255):
        raise ValueError("Expected 0 <= floor <= threshold <= 255")
    if duration is not None and duration <= 0:
        raise ValueError("--duration must be positive")
    if min_area < 1 or min_pixels < 1:
        raise ValueError("--min-area and --min-pixels must be positive")
    if progress_every < 0:
        raise ValueError("--progress-every must be nonnegative")
    if not (0 <= update_ratio <= 1 and 0 <= event_ratio <= 1):
        raise ValueError("--update-ratio and --event-ratio must be between 0 and 1")
    if not (0 <= max_background_difference_ratio <= 1):
        raise ValueError("--max-background-difference-ratio must be between 0 and 1")
    actual_start = start or 0.0
    source_duration = min(float(clean_meta["format"]["duration"]),
                          float(hard_meta["format"]["duration"]))
    total_source_frames = max(0, math.ceil(source_duration * float(fps) - 1e-6))
    skip_ranges, allow_ranges = validate_exceptions(
        [] if skip_frames is None else skip_frames,
        [] if allow_mismatch_frames is None else allow_mismatch_frames,
        total_source_frames)
    if actual_start >= source_duration:
        raise ValueError(f"--start must be earlier than the source duration ({source_duration:.3f}s)")
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
    if pgs_out is None and out is None:
        raise ValueError("An output path is required")
    if out is None and (comparison or diagnostics_every or diagnostics_events or cache):
        raise ValueError("Diagnostic options require --work-dir")
    diff_engine = DifferenceEngine(device)
    started = time.perf_counter()
    sources = [clean_path, hard_path]
    if cache:
        if out is None:
            raise ValueError("--cache requires --work-dir")
        sources = [out / "clean.ffv1.mkv", out / "hard.ffv1.mkv"]
        for src, dst in zip((clean_path, hard_path), sources):
            cache_segment(src, dst, actual_start, duration)
    cached_at = time.perf_counter()
    # These videos are CFR; frame boundaries follow the source frame rate.
    source_zero = float(video_stream(clean_meta).get("start_time", 0))
    first_pts = source_zero + math.ceil((actual_start-source_zero)*float(fps)-1e-9)/float(fps)
    first_source_frame = round((first_pts-source_zero)*float(fps))
    segment_end = min(source_duration, actual_start + duration) if duration is not None else source_duration
    expected_frames = max(0, math.ceil((segment_end-first_pts)*float(fps)-1e-6))
    outside_samples = background_samples(width, height, rois)
    if progress_every:
        print(f"Starting {expected_frames} frame pairs with {diff_engine.backend} backend "
              f"and {len(rois)} ROI(s)", flush=True)
    tracks = [{"roi_index": i, "box": list(box), "events": []} for i, box in enumerate(rois)]
    active = [None] * len(rois)
    comparison_proc = _comparison_start(out / "comparison.mp4", str(fps)) if comparison else None
    pgs = PGSWriter(pgs_out, width, height, float(fps), first_pts) if pgs_out else None
    metrics_sum = 0.0
    metrics_pixels = 0
    n = 0
    skipped_user_frames = 0
    allowed_mismatched_frames = 0
    missing = object()
    streams = []
    completed = False
    progress_inline = bool(progress_every and sys.stdout.isatty())
    progress_visible = False

    def close_event(ri: int, end: int):
        if active[ri] is not None:
            active[ri]["end_frame_exclusive"] = end
            active[ri]["end_seconds_exclusive"] = first_pts + end/float(fps)
            active[ri] = None
            if pgs:
                pgs.remove(ri)

    def show_progress():
        nonlocal progress_visible
        if progress_inline and n % progress_every == 0:
            rate = n/(time.perf_counter()-started)
            warmup_frames = round(120 * float(fps))
            if expected_frames > warmup_frames and n < warmup_frames:
                eta = "pending"
            else:
                remaining = max(0, expected_frames-n)/rate
                eta = f"{int(remaining//3600):02d}:{int(remaining%3600//60):02d}:{int(remaining%60):02d}"
            status = (f"{n}/{expected_frames} ({n/expected_frames:.1%}) "
                      f"{rate:.1f} fps ETA {eta}")
            # A wrapped status leaves stale rows behind when the cursor returns.
            columns = shutil.get_terminal_size((80, 24)).columns
            extra = f" skipped {skipped_user_frames} mismatches {allowed_mismatched_frames}"
            if len(status) + len(extra) < columns:
                status += extra
            print(f"\r\033[2K{status[:max(0, columns-1)]}", end="", flush=True)
            progress_visible = True

    try:
        streams = [frame_stream(src, width, height, None if cache else start,
                                None if cache else duration) for src in sources]
        for clean, hard in zip_longest(*streams, fillvalue=missing):
            if clean is missing or hard is missing:
                raise RuntimeError(f"Video frame counts diverge at pair {n}")
            if duration is not None and first_pts + n/float(fps) >= actual_start + duration - 1e-6:
                break
            source_frame = first_source_frame + n
            if contains(skip_ranges, source_frame):
                for ri in range(len(rois)):
                    close_event(ri, n)
                if pgs:
                    pgs.blank(n)
                if comparison_proc:
                    _comparison_frame(comparison_proc, clean, hard, [])
                skipped_user_frames += 1
                n += 1
                show_progress()
                continue
            if max_background_difference_ratio < 1:
                mismatch_ratio = background_difference_ratio(clean, hard, outside_samples, threshold)
                if mismatch_ratio > max_background_difference_ratio:
                    if not contains(allow_ranges, source_frame):
                        timestamp = first_pts + n/float(fps)
                        raise RuntimeError(
                            f"Frame mismatch at {_timecode(timestamp)} "
                            f"(source frame {source_frame}, zero-based; segment pair {n}): "
                            f"{mismatch_ratio:.2%} of sampled comparison pixels differ "
                            f"(limit {max_background_difference_ratio:.2%}). "
                            "Mark a skip or allow-mismatch range in the ROI editor.")
                    allowed_mismatched_frames += 1
            regions = []
            event_started = False
            for ri, box in enumerate(rois):
                x0, y0, x1, y1 = box
                sl = np.s_[y0:y1, x0:x1]
                c, h = clean[sl], hard[sl]
                d = diff_engine.difference(c, h)
                mask = mask_from_difference(d, threshold, floor, min_area)
                count = int(mask.sum())
                is_active = count >= min_pixels
                thumb = mask[::4, ::4] if is_active else None
                current = active[ri]
                changed = 0.0
                if current is not None and is_active:
                    reference = current["_key_mask"]
                    union = np.count_nonzero(thumb | reference)
                    changed = np.count_nonzero(thumb ^ reference)/union if union else 0.0
                # Accumulated captions must split on smaller layout changes;
                # otherwise pixels from consecutive lines get merged together.
                boundary_ratio = (min(event_ratio, .3)
                                  if current is not None and "_accumulator" in current
                                  else event_ratio)
                if current is not None and (not is_active or changed >= boundary_ratio):
                    close_event(ri, n)
                    current = None
                rgba = None
                if is_active:
                    make_update = current is None or changed >= update_ratio
                    accumulator = current.get("_accumulator") if current is not None else None
                    if make_update or accumulator is not None:
                        rgba = estimate_rgba(c, h, mask)
                    if current is None:
                        current = {"start_frame": n, "start_seconds": first_pts+n/float(fps),
                                   "updates": []}
                        tracks[ri]["events"].append(current)
                        active[ri] = current
                        event_started = True
                        if is_monochrome_overlay(rgba):
                            accumulator = MonochromeAccumulator(rgba.shape)
                            current["_accumulator"] = accumulator
                    if accumulator is not None:
                        if is_monochrome_overlay(rgba):
                            accumulator.add(rgba)
                        # Refresh a static caption as changing backgrounds
                        # reveal pixels that were invisible in earlier frames.
                        make_update = (make_update or
                                       n - current.get("_last_emit", n) >= 8)
                    if make_update:
                        rendered = accumulator.image() if accumulator is not None else rgba
                        if edge_cleanup and accumulator is not None:
                            rendered = clean_caption_edges(rendered, h)
                        image_path = Path("events") / f"roi_{ri:02d}" / f"frame_{n:07d}.png"
                        if out is not None:
                            _save(out / image_path, rendered)
                        if pgs:
                            pgs.set(ri, box, rendered)
                        current["updates"].append({"frame": n, "seconds": first_pts+n/float(fps),
                                                   "png": str(image_path)})
                        current["_key_mask"] = thumb.copy()
                        current["_last_emit"] = n
                    if rgba is None and (comparison or (diagnostics_every and n % diagnostics_every == 0)):
                        rgba = estimate_rgba(c, h, mask)
                    if rgba is not None and count:
                        overlay_pixels = rgba[mask]
                        alpha = overlay_pixels[:, 3:4].astype(np.float32) / 255
                        reconstructed = np.clip(
                            overlay_pixels[:, :3] * alpha + c[mask] * (1-alpha),
                            0, 255).astype(np.uint8)
                        metrics_sum += float(np.abs(reconstructed.astype(np.int16) - h[mask]).sum())
                        metrics_pixels += count * 3
                if comparison or (diagnostics_every and n % diagnostics_every == 0) or diagnostics_events:
                    if rgba is None:
                        rgba = estimate_rgba(c, h, mask)
                    regions.append((box, d, mask, rgba))
            if comparison_proc:
                _comparison_frame(comparison_proc, clean, hard, regions)
            if (diagnostics_every and n % diagnostics_every == 0) or (diagnostics_events and event_started):
                _diagnostic(out, n, clean, hard, regions, width, height)
            if pgs:
                pgs.commit(n)
            n += 1
            show_progress()
        completed = True
    finally:
        if progress_visible:
            print(flush=True)
        for stream in streams:
            stream.close()
        if pgs and not completed:
            pgs.abort()
        if comparison_proc:
            comparison_proc.stdin.close()
            if comparison_proc.wait():
                if pgs:
                    pgs.abort()
                raise RuntimeError("Comparison video encoding failed")
    for ri in range(len(rois)):
        close_event(ri, n)
    try:
        pgs_result = pgs.finish(n) if pgs else None
    except Exception:
        pgs.abort()
        raise
    for track in tracks:
        for event in track["events"]:
            event.pop("_key_mask", None)
            event.pop("_accumulator", None)
            event.pop("_last_emit", None)
    elapsed = time.perf_counter()-started
    report = {"inputs": [str(clean_path), str(hard_path)], "metadata": [clean_meta, hard_meta],
              "start": actual_start, "duration_limit": duration, "first_frame_pts_estimate": first_pts,
              "frames": n, "fps": str(fps), "rois": rois, "tracks": tracks,
              "skip_frames": skip_ranges, "allow_mismatch_frames": allow_ranges,
              "skipped_user_frames": skipped_user_frames,
              "allowed_mismatched_frames": allowed_mismatched_frames,
              "expected_frames_estimate": expected_frames,
              "cache_seconds": cached_at-started, "total_seconds": elapsed,
              "frame_pairs_per_second": n/elapsed if elapsed else None,
              "estimated_8h_hours": 8*3600*float(fps)/(n/elapsed)/3600 if n else None,
              "estimated_full_input_hours": source_duration*float(fps)/(n/elapsed)/3600 if n else None,
              "mean_saved_overlay_mask_mae": metrics_sum/metrics_pixels if metrics_pixels else None,
              "peak_python_ram_mib": _peak_ram_mib(resource.RUSAGE_SELF) if resource else None,
              "peak_ffmpeg_child_ram_mib": _peak_ram_mib(resource.RUSAGE_CHILDREN) if resource else None,
              "difference_backend": diff_engine.backend,
              "gpu": diff_engine.gpu_stats(),
              "pgs": pgs_result,
              "parameters": {"threshold": threshold, "floor": floor, "min_area": min_area,
                             "min_pixels": min_pixels, "update_ratio": update_ratio,
                             "event_ratio": event_ratio, "cache": cache,
                             "max_background_difference_ratio": max_background_difference_ratio,
                             "device": device,
                             "edge_cleanup": edge_cleanup,
                             "comparison": comparison, "diagnostics_every": diagnostics_every,
                             "diagnostics_events": diagnostics_events}}
    if out is not None:
        (out / "manifest.json").write_text(json.dumps(report, indent=2))
    return report
