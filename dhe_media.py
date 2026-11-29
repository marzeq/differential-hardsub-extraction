"""FFprobe metadata and bounded FFmpeg frame streaming."""
from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path

import numpy as np


def probe(path: str | Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Source file not found: {path}")
    cmd = [
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration,start_time,size:stream=index,codec_type,codec_name,width,height,pix_fmt,"
        "r_frame_rate,avg_frame_rate,time_base,start_time,duration,color_range,color_space,"
        "color_transfer,color_primaries,sample_rate,channels", "-of", "json", str(path)]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode:
        raise RuntimeError(f"ffprobe failed for {path}: {proc.stderr.decode(errors='replace').strip()}")
    result = json.loads(proc.stdout)
    result["path"] = str(path.resolve())
    return result


def video_stream(meta: dict) -> dict:
    return next(s for s in meta["streams"] if s["codec_type"] == "video")


def compatible(clean: dict, hard: dict) -> tuple[int, int, Fraction]:
    c, h = video_stream(clean), video_stream(hard)
    for key in ("width", "height", "avg_frame_rate"):
        if c[key] != h[key]:
            raise ValueError(f"Video {key} differs: {c[key]} versus {h[key]}")
    if abs(float(clean["format"]["duration"]) - float(hard["format"]["duration"])) > 0.1:
        raise ValueError("Video durations differ by more than 100 ms; align them before extraction")
    return int(c["width"]), int(c["height"]), Fraction(c["avg_frame_rate"])


def frame_stream(path: str | Path, width: int, height: int, start: float | None = None,
                 duration: float | None = None):
    """Yield RGB frames without materializing the video; seek before decoding."""
    size = width * height * 3
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start is not None:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(path)]
    if duration is not None:
        cmd += ["-t", str(duration)]
    cmd += ["-map", "0:v:0", "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=size * 2)
    completed = False
    try:
        while True:
            data = proc.stdout.read(size)
            if not data:
                completed = True
                break
            if len(data) != size:
                raise RuntimeError(f"Partial decoded frame from {path}")
            # The bytes returned by read remain valid after the next read. The
            # extractor only reads source frames, so an extra copy is unnecessary.
            yield np.frombuffer(data, np.uint8).reshape(height, width, 3)
    finally:
        if not completed and proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        if proc.wait() and completed:
            raise RuntimeError(f"FFmpeg decoding failed for {path}")


def cache_segment(src: str | Path, dst: str | Path, start: float, duration: float):
    dst = Path(dst)
    if dst.exists():
        return
    tmp = dst.with_suffix(dst.suffix + ".partial")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", str(start), "-i", str(src),
           "-t", str(duration), "-map", "0:v:0", "-an", "-fps_mode", "passthrough",
           "-c:v", "ffv1", "-level", "3", "-f", "matroska", "-y", str(tmp)]
    subprocess.run(cmd, check=True)
    tmp.replace(dst)
