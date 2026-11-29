"""Encode extracted RGBA subtitle updates as a standalone PGS .sup stream."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image


def _segment(kind: int, payload: bytes, pts: int) -> bytes:
    if len(payload) > 65535:
        raise ValueError("PGS segment exceeds 65535 bytes")
    return b"PG" + (pts & 0xffffffff).to_bytes(4, "big") * 2 + bytes([kind]) + len(payload).to_bytes(2, "big") + payload


def _rle(indices: np.ndarray) -> bytes:
    result = bytearray()
    for row in indices:
        x = 0
        while x < len(row):
            color = int(row[x])
            end = x + 1
            while end < len(row) and row[end] == color and end - x < 16383:
                end += 1
            count = end - x
            if color and count == 1:
                result.append(color)
            elif count < 64:
                result.extend((0, (0x80 if color else 0) | count))
                if color:
                    result.append(color)
            else:
                result.extend((0, (0xc0 if color else 0x40) | (count >> 8), count & 255))
                if color:
                    result.append(color)
            x = end
        result.extend((0, 0))
    return bytes(result)


def _ycrcb(r: int, g: int, b: int, height: int) -> tuple[int, int, int]:
    # PGS uses video-range YCbCr; FFmpeg decodes HD PGS using BT.709.
    kr, kb = (.2126, .0722) if height > 576 else (.299, .114)
    kg = 1 - kr - kb
    y = kr*r + kg*g + kb*b
    return (round(16 + 219*y/255),
            round(128 + 224*(r-y)/(2*(1-kr)*255)),
            round(128 + 224*(b-y)/(2*(1-kb)*255)))


def _bitmap(image: Image.Image, height: int) -> tuple[bytes, bytes]:
    quantized = image.quantize(colors=255, method=Image.Quantize.FASTOCTREE)
    rgba = quantized.palette.getdata()[1]
    raw = np.asarray(quantized, dtype=np.uint8)
    palette = np.frombuffer(rgba, np.uint8).reshape(-1, 4)
    used = np.unique(raw[np.asarray(image)[:, :, 3] != 0])
    remap = np.zeros(256, np.uint8)
    entries = bytearray((0, 16, 128, 128, 0))
    next_id = 1
    for old in used:
        r, g, b, a = map(int, palette[int(old)])
        if a == 0:
            continue
        remap[int(old)] = next_id
        y, cr, cb = _ycrcb(r, g, b, height)
        entries.extend((next_id, y, cr, cb, a))
        next_id += 1
    mapped = remap[raw]
    mapped[np.asarray(image)[:, :, 3] == 0] = 0
    return bytes(entries), _rle(mapped)


def _display(image: Image.Image | None, x: int, y: int, width: int, height: int,
             pts: int, number: int) -> bytes:
    object_count = 1 if image is not None else 0
    pcs = (width.to_bytes(2, "big") + height.to_bytes(2, "big") + b"\x10" +
           (number & 0xffff).to_bytes(2, "big") + b"\x80\x00\x00" +
           bytes([object_count]))
    chunks = []
    if image is not None:
        iw, ih = image.size
        pcs += b"\x00\x00\x00\x00" + x.to_bytes(2, "big") + y.to_bytes(2, "big")
        palette, encoded = _bitmap(image, height)
        window = b"\x01\x00" + x.to_bytes(2, "big") + y.to_bytes(2, "big") + iw.to_bytes(2, "big") + ih.to_bytes(2, "big")
        chunks.append(_segment(0x17, window, pts))
        chunks.append(_segment(0x14, b"\x00\x00" + palette, pts))
        base = b"\x00\x00\x00"
        first = encoded[:65524]
        remaining = encoded[65524:]
        first_payload = (base + bytes([0xc0 if not remaining else 0x80]) +
                         (len(encoded)+4).to_bytes(3, "big") + iw.to_bytes(2, "big") +
                         ih.to_bytes(2, "big") + first)
        chunks.append(_segment(0x15, first_payload, pts))
        while remaining:
            part, remaining = remaining[:65531], remaining[65531:]
            chunks.append(_segment(0x15, base + bytes([0x40 if not remaining else 0x00]) + part, pts))
    return _segment(0x16, pcs, pts) + b"".join(chunks) + _segment(0x80, b"", pts)


class PGSWriter:
    """Stream display sets without keeping per-frame PNGs on disk."""

    def __init__(self, output: Path, width: int, height: int, fps: float, first_pts: float):
        self.output = output
        self.temporary = output.with_suffix(output.suffix + ".partial")
        output.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.temporary.open("wb")
        self.width, self.height = width, height
        self.fps, self.first_pts = fps, first_pts
        self.layers: dict[int, tuple[tuple[int, int, int, int], np.ndarray]] = {}
        self.dirty = False
        self.count = 0
        self.closed = False

    def set(self, index: int, box: tuple[int, int, int, int], rgba: np.ndarray) -> None:
        self.layers[index] = (box, rgba.copy())
        self.dirty = True

    def remove(self, index: int) -> None:
        if index in self.layers:
            del self.layers[index]
            self.dirty = True

    def _image(self) -> tuple[Image.Image | None, int, int]:
        if not self.layers:
            return None, 0, 0
        x0 = min(box[0] for box, _ in self.layers.values())
        y0 = min(box[1] for box, _ in self.layers.values())
        x1 = max(box[2] for box, _ in self.layers.values())
        y1 = max(box[3] for box, _ in self.layers.values())
        canvas = Image.new("RGBA", (x1-x0, y1-y0))
        for box, rgba in self.layers.values():
            canvas.alpha_composite(Image.fromarray(rgba), (box[0]-x0, box[1]-y0))
        bounds = canvas.getbbox()
        if bounds is None:
            return None, 0, 0
        return canvas.crop(bounds), x0+bounds[0], y0+bounds[1]

    def commit(self, frame: int) -> None:
        if not self.dirty:
            return
        image, x, y = self._image()
        pts = round((self.first_pts + frame/self.fps)*90000)
        self.stream.write(_display(image, x, y, self.width, self.height, pts, self.count))
        self.count += 1
        self.dirty = False

    def blank(self, frame: int) -> None:
        """Write an empty display set at a skipped frame's original timestamp."""
        self.layers.clear()
        self.dirty = True
        self.commit(frame)

    def finish(self, frame: int) -> dict:
        self.layers.clear()
        self.dirty = True
        self.commit(frame)
        self.stream.close()
        self.temporary.replace(self.output)
        self.closed = True
        return {"display_sets": self.count, "bytes": self.output.stat().st_size}

    def abort(self) -> None:
        if not self.closed:
            self.stream.close()
            self.temporary.unlink(missing_ok=True)
            self.closed = True


