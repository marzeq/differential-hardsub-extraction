"""Local browser editor for extraction regions of interest."""
from __future__ import annotations

import argparse
import json
import subprocess
import webbrowser
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from dhe_media import probe, video_stream


ROOT = Path(__file__).resolve().parent
PAGE = ROOT / "roi_editor.html"


def timestamp(value: str) -> float:
    try:
        parts = value.split(":")
        if not 1 <= len(parts) <= 3 or any(not part for part in parts):
            raise ValueError
        seconds = sum(float(part) * 60 ** i for i, part in enumerate(reversed(parts)))
        if not 0 <= seconds < float("inf"):
            raise ValueError
        return seconds
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected nonnegative seconds or HH:MM:SS") from exc


def make_handler(video: Path, width: int, height: int, duration: float, fps: float):
    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, status: int, content: bytes, mime: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)

        def send_json(self, status: int, data: dict) -> None:
            self.send_bytes(status, json.dumps(data).encode(), "application/json; charset=utf-8")

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path == "/":
                self.send_bytes(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/roi_editor.js":
                self.send_bytes(200, (ROOT / "roi_editor.js").read_bytes(),
                                "text/javascript; charset=utf-8")
            elif url.path == "/api/state":
                self.send_json(200, {"video": video.name, "width": width,
                                     "height": height, "duration": duration,
                                     "fps": fps})
            elif url.path == "/api/frame":
                try:
                    params = parse_qs(url.query)
                    t = timestamp(params["time"][0])
                    if t >= duration:
                        raise ValueError("Timestamp must be within the video")
                    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", str(t),
                               "-i", str(video), "-map", "0:v:0", "-frames:v", "1",
                               "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
                    result = subprocess.run(command, capture_output=True, timeout=45)
                    if result.returncode or not result.stdout:
                        raise RuntimeError(result.stderr.decode(errors="replace").strip() or
                                           "Could not decode preview frame")
                    self.send_bytes(200, result.stdout, "image/jpeg")
                except (KeyError, IndexError, ValueError, argparse.ArgumentTypeError,
                        RuntimeError, subprocess.TimeoutExpired) as exc:
                    self.send_json(400, {"error": str(exc)})
            else:
                self.send_json(404, {"error": "Not found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Draw subtitle ROIs while scrubbing a video")
    parser.add_argument("video", type=Path, help="Video to use for the preview")
    parser.add_argument("--port", type=int, default=0, help="Localhost port; 0 selects a free port")
    parser.add_argument("--no-browser", action="store_true", help="Only print the editor URL")
    args = parser.parse_args()
    try:
        metadata = probe(args.video)
        stream = video_stream(metadata)
        width, height = int(stream["width"]), int(stream["height"])
        duration = float(metadata["format"]["duration"])
        fps = float(Fraction(stream["avg_frame_rate"]))
        handler = make_handler(args.video.resolve(), width, height, duration, fps)
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except (OSError, ValueError, RuntimeError, StopIteration) as exc:
        parser.error(str(exc))
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"ROI editor: {url}", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
