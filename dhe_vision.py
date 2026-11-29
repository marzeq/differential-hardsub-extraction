"""ROI-local differencing, filtering, and provisional alpha reconstruction."""
from __future__ import annotations

import numpy as np
import cv2


_CROSS = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))


def difference(clean: np.ndarray, hard: np.ndarray) -> np.ndarray:
    channels = cv2.absdiff(clean, hard)
    return cv2.max(cv2.max(channels[:, :, 0], channels[:, :, 1]), channels[:, :, 2])


def background_samples(width: int, height: int, rois: list[tuple[int, int, int, int]],
                       stride: int = 16) -> np.ndarray:
    """Select sparse pixels outside the subtitle regions for a footage match check."""
    ys = np.arange(0, height, stride)
    xs = np.arange(0, width, stride)
    outside = np.ones((len(ys), len(xs)), dtype=bool)
    for x0, y0, x1, y1 in rois:
        outside[np.ix_((ys >= y0) & (ys < y1), (xs >= x0) & (xs < x1))] = False
    if not outside.any():
        outside[:] = True
    return outside


def background_difference_ratio(clean: np.ndarray, hard: np.ndarray,
                                outside: np.ndarray, threshold: int,
                                stride: int = 16) -> float:
    if not outside.any():
        return 0.0
    a = clean[::stride, ::stride][outside].astype(np.int16)
    b = hard[::stride, ::stride][outside].astype(np.int16)
    return float((np.abs(a - b).max(axis=1) >= threshold).mean())


class DifferenceEngine:
    """Compute the RGB frame difference on CPU or an optional PyTorch GPU."""

    def __init__(self, device: str = "auto") -> None:
        if device not in ("auto", "cpu", "gpu"):
            raise ValueError("--device must be auto, cpu or gpu")
        self.device = device
        self.torch = None
        self.backend = "cpu"
        if device != "cpu":
            try:
                import torch
                available = torch.cuda.is_available()
                if available:
                    torch.cuda.reset_peak_memory_stats()
            except (ImportError, OSError, RuntimeError) as exc:
                if device == "gpu":
                    raise ValueError("--device gpu requires a working CUDA- or ROCm-enabled PyTorch installation") from exc
                return
            if not available:
                if device == "gpu":
                    raise ValueError("PyTorch cannot access a CUDA or ROCm GPU; use --device cpu")
                return
            self.torch = torch
            self.backend = "rocm" if torch.version.hip else "cuda"

    def difference(self, clean: np.ndarray, hard: np.ndarray) -> np.ndarray:
        if self.torch is None:
            return difference(clean, hard)
        torch = self.torch
        with torch.no_grad():
            c = torch.from_numpy(np.ascontiguousarray(clean)).to("cuda")
            h = torch.from_numpy(np.ascontiguousarray(hard)).to("cuda")
            diff = (h.to(torch.int16) - c.to(torch.int16)).abs().amax(dim=2)
            return diff.to(torch.uint8).cpu().numpy()

    def gpu_stats(self) -> dict | None:
        if self.torch is None:
            return None
        return {"backend": self.backend,
                "device_name": self.torch.cuda.get_device_name(),
                "peak_reserved_vram_mib": self.torch.cuda.max_memory_reserved() / 1024**2}


def mask_from_difference(diff: np.ndarray, threshold: int = 30, floor: int = 7,
                         min_area: int = 80) -> np.ndarray:
    seed = np.ascontiguousarray((diff >= threshold).astype(np.uint8))
    nearby = cv2.dilate(seed, _CROSS, iterations=3)
    components = cv2.dilate(seed, _CROSS, iterations=2)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(components, connectivity=4)
    keep = stats[:, cv2.CC_STAT_AREA] >= min_area
    keep[0] = False
    return (diff >= floor) & nearby.astype(bool) & keep[labels]


def estimate_rgba(clean: np.ndarray, hard: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Estimate one possible overlay; alpha and colour are not uniquely observable."""
    out = np.zeros((*clean.shape[:2], 4), np.uint8)
    if not np.any(mask):
        return out
    # Caption pixels occupy only a small part of a wide ROI. Keep the padding
    # used by the morphology below, but avoid processing the empty margins.
    x, y, w, h = cv2.boundingRect(mask.astype(np.uint8))
    x0, y0 = max(0, x-3), max(0, y-3)
    x1, y1 = min(mask.shape[1], x+w+3), min(mask.shape[0], y+h+3)
    sl = np.s_[y0:y1, x0:x1]
    out[sl] = _estimate_rgba_crop(clean[sl], hard[sl], mask[sl])
    return out


def _estimate_rgba_crop(clean: np.ndarray, hard: np.ndarray, mask: np.ndarray) -> np.ndarray:
    out = np.zeros((*clean.shape[:2], 4), np.uint8)
    cf, hf = clean[mask].astype(np.float32), hard[mask].astype(np.float32)
    delta = hf - cf
    d0, d1, d2 = delta.T
    h0, h1, h2 = hf.T
    c0, c1, c2 = cf.T
    brightness = (h0 + h1 + h2) / 3
    chroma = np.maximum(np.maximum(h0, h1), h2) - np.minimum(np.minimum(h0, h1), h2)
    strong = np.maximum(np.maximum(np.abs(d0), np.abs(d1)), np.abs(d2)) >= 40
    neutral = (chroma < 25) & ((brightness > 210) | (brightness < 45))
    if strong.sum() >= 100 and neutral[strong].mean() >= .7:
        # White captions with black outlines need only two palette colours.
        # Fitting those endpoints avoids coloured fringes from independently
        # estimating RGB at every antialiased or compressed edge pixel.
        w0, w1, w2 = 255-c0, 255-c1, 255-c2
        white_alpha = np.clip((d0*w0 + d1*w1 + d2*w2) /
                              np.maximum(w0*w0 + w1*w1 + w2*w2, 1), 0, 1)
        black_alpha = np.clip((-d0*c0 - d1*c1 - d2*c2) /
                              np.maximum(c0*c0 + c1*c1 + c2*c2, 1), 0, 1)
        ew0, ew1, ew2 = d0-white_alpha*w0, d1-white_alpha*w1, d2-white_alpha*w2
        eb0, eb1, eb2 = d0+black_alpha*c0, d1+black_alpha*c1, d2+black_alpha*c2
        white_error = ew0*ew0 + ew1*ew1 + ew2*ew2
        black_error = eb0*eb0 + eb1*eb1 + eb2*eb2
        is_white = np.where(brightness > 190, True,
                            np.where(brightness < 65, False, white_error < black_error))
        pixels = np.zeros((len(cf), 4), np.uint8)
        pixels[is_white, :3] = 255
        pixels[:, 3] = np.rint(np.where(is_white, white_alpha, black_alpha) * 255).astype(np.uint8)
        solid_white = (brightness > 210) & (chroma < 25)
        solid_black = (brightness < 45) & (chroma < 25)
        pixels[solid_white, :3] = 255
        pixels[solid_black, :3] = 0
        pixels[solid_white | solid_black, 3] = 255
        out[mask] = pixels
        # A letter can match the clean background at isolated pixels. Repair
        # one-pixel gaps only when the hardsub pixel is clearly white or black.
        closed = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE,
                                 np.ones((3, 3), np.uint8)).astype(bool)
        gaps = closed & ~mask
        hard_brightness = hard.mean(axis=2)
        gaps &= (hard_brightness > 210) | (hard_brightness < 45)
        out[gaps, :3] = np.where(hard_brightness[gaps, None] > 128, 255, 0)
        out[gaps, 3] = 255
        return out
    bright = hf.mean(1) >= cf.mean(1)
    white_alpha = np.max(np.maximum(hf - cf, 0) / np.maximum(255 - cf, 1), axis=1)
    black_alpha = np.max(np.maximum(cf - hf, 0) / np.maximum(cf, 1), axis=1)
    alpha = np.clip(np.where(bright, white_alpha, black_alpha), 0, 1)
    fg = np.clip((hf - (1 - alpha[:, None]) * cf) / np.maximum(alpha[:, None], .02), 0, 255)
    pixels = np.empty((len(alpha), 4), np.uint8)
    pixels[:, :3] = fg.astype(np.uint8)
    pixels[:, 3] = np.rint(alpha * 255).astype(np.uint8)
    pixels[alpha <= .02, :3] = 0
    out[mask] = pixels
    return out


def is_monochrome_overlay(rgba: np.ndarray) -> bool:
    pixels = rgba[rgba[:, :, 3] != 0, :3]
    return bool(len(pixels) and np.all(pixels[:, 0] == pixels[:, 1]) and
                np.all(pixels[:, 1] == pixels[:, 2]) and
                np.all((pixels[:, 0] == 0) | (pixels[:, 0] == 255)))


class MonochromeAccumulator:
    """Recover caption pixels hidden by similar colors in individual frames."""

    def __init__(self, shape: tuple[int, int, int]):
        self.white_alpha = np.zeros(shape[:2], np.uint8)
        self.black_alpha = np.zeros(shape[:2], np.uint8)
        self.white_votes = np.zeros(shape[:2], np.uint32)
        self.black_votes = np.zeros(shape[:2], np.uint32)
        self.white_support = np.zeros(shape[:2], np.uint16)
        self.black_support = np.zeros(shape[:2], np.uint16)
        self.frames = 0

    def add(self, rgba: np.ndarray) -> None:
        self.frames += 1
        alpha = rgba[:, :, 3]
        white = rgba[:, :, 0] == 255
        np.maximum(self.white_alpha, np.where(white, alpha, 0), out=self.white_alpha)
        np.maximum(self.black_alpha, np.where(white, 0, alpha), out=self.black_alpha)
        self.white_votes += (alpha * white).astype(np.uint32)
        self.black_votes += (alpha * ~white).astype(np.uint32)
        self.white_support += (white & (alpha >= 80)).astype(np.uint16)
        self.black_support += (~white & (alpha >= 80)).astype(np.uint16)

    def image(self) -> np.ndarray:
        white = self.white_votes >= self.black_votes
        out = np.zeros((*white.shape, 4), np.uint8)
        out[white, :3] = 255
        out[:, :, 3] = np.where(white, self.white_alpha, self.black_alpha)
        if self.frames >= 3:
            support = np.where(white, self.white_support, self.black_support)
            out[support < 2, 3] = 0
        return out


def clean_caption_edges(rgba: np.ndarray, hard: np.ndarray | None = None) -> np.ndarray:
    """Repair small gaps inside white strokes and discard isolated edge noise."""
    out = rgba.copy()
    if hard is not None:
        # A bright background can leave a persistent false white rim in the
        # accumulated bitmap. On a darker frame the hardsub itself reveals
        # that these pixels are black, so do not keep displaying them as white.
        false_white = ((out[:, :, 0] > 128) & (out[:, :, 3] > 0) &
                       (hard.mean(axis=2) < 120))
        out[false_white] = 0
    alpha = out[:, :, 3]
    white = (out[:, :, 0] > 128) & (alpha >= 80)
    strong_black = (out[:, :, 0] < 128) & (alpha >= 128)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    closed = cv2.morphologyEx(white.astype(np.uint8), cv2.MORPH_CLOSE, kernel).astype(bool)
    fill = closed & ~white & ~strong_black
    count, labels, stats, _ = cv2.connectedComponentsWithStats((~white).astype(np.uint8), 8)
    height, width = white.shape
    for index in range(1, count):
        x, y, w, h, area = stats[index]
        if area > 20 or x == 0 or y == 0 or x+w == width or y+h == height:
            continue
        hole = labels == index
        if not np.any(strong_black[hole]):
            fill |= hole
    out[fill, :3] = 255
    out[fill, 3] = 255

    core = out[:, :, 3] >= 128
    near_edge = cv2.dilate(core.astype(np.uint8), kernel).astype(bool)
    out[~near_edge] = 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        (out[:, :, 3] > 0).astype(np.uint8), 8)
    for index in range(1, count):
        if stats[index, cv2.CC_STAT_AREA] < 6:
            out[labels == index] = 0
    return out


def composite_region(target: np.ndarray, overlay: np.ndarray, x0: int, y0: int) -> None:
    h, w = overlay.shape[:2]
    region = target[y0:y0+h, x0:x0+w]
    alpha = overlay[..., 3:4].astype(np.float32) / 255
    region[:] = np.clip(overlay[..., :3] * alpha + region * (1 - alpha), 0, 255).astype(np.uint8)


def parse_rois(raw: list, width: int, height: int) -> list[tuple[int, int, int, int]]:
    rois = [tuple(map(int, box)) for box in raw] if raw else [(0, 0, width, height)]
    for box in rois:
        if len(box) != 4 or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height):
            raise ValueError(f"Invalid ROI {box}; frame is {width}x{height}")
    for i, a in enumerate(rois):
        for b in rois[i+1:]:
            if max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3]):
                raise ValueError(f"ROIs overlap: {a}, {b}; use disjoint regions")
    return rois
