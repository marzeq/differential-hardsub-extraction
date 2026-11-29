"""Command-line interface for paired-video subtitle extraction."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from dhe_media import compatible, probe
from dhe_pipeline import extract


def timestamp(value: str) -> float:
    parts = value.split(":")
    if len(parts) > 3:
        raise argparse.ArgumentTypeError("Expected seconds or HH:MM:SS")
    try:
        result = sum(float(part)*60**i for i, part in enumerate(reversed(parts)))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected seconds or HH:MM:SS") from exc
    if result < 0:
        raise argparse.ArgumentTypeError("Timestamp must be nonnegative")
    return result


def _roi_config(args) -> dict:
    data = {}
    if args.roi_file:
        data = json.loads(args.roi_file.read_text())
        if not isinstance(data, dict) or not isinstance(data.get("rois"), list):
            raise ValueError("ROI JSON must be an object with a 'rois' array")
    return {"rois": ([list(map(int, value.split(","))) for value in args.roi]
                     if args.roi else data.get("rois", [])),
            "skip_frames": data.get("skip_frames", []),
            "allow_mismatch_frames": data.get("allow_mismatch_frames", [])}


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python differential_hardsub_extraction.py",
        description="Extract provisional bitmap subtitle overlays from aligned clean and hardsubbed videos")
    sub = ap.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect", help="Show metadata and compatibility")
    inspect.add_argument("clean", type=Path)
    inspect.add_argument("hard", type=Path)

    run = sub.add_parser("extract", help="Stream full videos by default; optionally limit to a segment")
    run.add_argument("clean", type=Path)
    run.add_argument("hard", type=Path)
    run.add_argument("--out", type=Path, default=Path("subtitles.sup"),
                     help="Output PGS .sup file (default: subtitles.sup)")
    run.add_argument("--work-dir", type=Path,
                     help="Keep intermediate PNGs and manifest for debugging")
    run.add_argument("--start", type=timestamp, help="Optional development seek point")
    run.add_argument("--duration", type=timestamp, help="Optional development duration")
    run.add_argument("--roi-file", type=Path,
                     help="ROI JSON file (*.roi.json) with boxes and optional timeline ranges")
    run.add_argument("--roi", action="append", metavar="X0,Y0,X1,Y1",
                     help="Repeat to override the ROI file; omitted means full frame")
    run.add_argument("--device", choices=("auto", "cpu", "gpu"), default="auto",
                     help="Device for frame comparison (default: auto; GPU requires CUDA or ROCm PyTorch)")
    run.add_argument("--threshold", type=int, default=30)
    run.add_argument("--floor", type=int, default=7)
    run.add_argument("--min-area", type=int, default=80)
    run.add_argument("--min-pixels", type=int, default=150)
    run.add_argument("--update-ratio", type=float, default=.15)
    run.add_argument("--event-ratio", type=float, default=.55)
    run.add_argument("--max-background-difference-ratio", type=float, default=.05,
                     help="Stop when this fraction of sampled background pixels differs (default: 0.05; 1 disables)")
    run.add_argument("--cache", action="store_true", help="Cache a limited segment as lossless FFV1")
    run.add_argument("--comparison", action="store_true", help="Write a three-panel review video")
    run.add_argument("--diagnostics-every", type=int, default=0, metavar="N",
                     help="Write full diagnostic frames every N frames")
    run.add_argument("--diagnostics-events", action="store_true")
    run.add_argument("--edge-cleanup", action="store_true",
                     help="Repair small gaps inside monochrome letters and remove isolated edge noise")
    run.add_argument("--progress-every", type=int, default=100, metavar="N",
                     help="Report progress every N frame pairs (default: 100; 0 disables reporting)")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = parser()
    a = ap.parse_args(argv)
    if a.command == "inspect":
        try:
            c, h = probe(a.clean), probe(a.hard)
            width, height, fps = compatible(c, h)
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
            ap.error(str(exc))
        print(json.dumps({"compatible": True, "width": width, "height": height,
                          "fps": str(fps), "clean": c, "hard": h}, indent=2))
        return 0
    if a.command == "extract":
        try:
            if a.out.suffix.lower() != ".sup":
                raise ValueError("--out must be a .sup file")
            if (a.cache or a.comparison or a.diagnostics_every or a.diagnostics_events) and not a.work_dir:
                raise ValueError("--cache, --comparison and diagnostics require --work-dir")
            roi_config = _roi_config(a)
            result = extract(a.clean, a.hard, a.work_dir, pgs_out=a.out,
                             start=a.start, duration=a.duration,
                             roi_spec=roi_config["rois"],
                             skip_frames=roi_config["skip_frames"],
                             allow_mismatch_frames=roi_config["allow_mismatch_frames"],
                             device=a.device,
                             threshold=a.threshold, floor=a.floor,
                             min_area=a.min_area, min_pixels=a.min_pixels,
                             update_ratio=a.update_ratio, event_ratio=a.event_ratio,
                             max_background_difference_ratio=a.max_background_difference_ratio,
                             cache=a.cache, comparison=a.comparison,
                             edge_cleanup=a.edge_cleanup,
                             diagnostics_every=a.diagnostics_every,
                             diagnostics_events=a.diagnostics_events,
                             progress_every=a.progress_every)
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
            ap.error(str(exc))
        print(json.dumps({"output": str(a.out), "pgs": result["pgs"], "difference_backend": result["difference_backend"],
            "gpu": result["gpu"], **{k: result[k] for k in ("frames", "total_seconds",
            "frame_pairs_per_second", "estimated_full_input_hours", "peak_python_ram_mib",
            "skipped_user_frames", "allowed_mismatched_frames")}}, indent=2))
        return 0
    return 1
