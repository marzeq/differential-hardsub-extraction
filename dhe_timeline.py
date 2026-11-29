"""Frame-accurate extraction exceptions from ROI JSON files."""
from __future__ import annotations

from bisect import bisect_right


def validate_ranges(raw: object, name: str, total_frames: int) -> list[tuple[int, int]]:
    if not isinstance(raw, list):
        raise ValueError(f"{name} must be an array of [start_frame, end_frame_exclusive] pairs")
    result = []
    for pair in raw:
        if (not isinstance(pair, list) or len(pair) != 2 or
                any(type(value) is not int for value in pair) or
                not 0 <= pair[0] < pair[1] <= total_frames):
            raise ValueError(f"Invalid {name} range {pair!r}; expected 0 <= start < end <= {total_frames}")
        result.append((pair[0], pair[1]))
    result.sort()
    for previous, current in zip(result, result[1:]):
        if current[0] < previous[1]:
            raise ValueError(f"Overlapping {name} ranges: {previous} and {current}")
    return result


def validate_exceptions(skip: object, allow: object, total_frames: int
                        ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    skips = validate_ranges(skip, "skip_frames", total_frames)
    allows = validate_ranges(allow, "allow_mismatch_frames", total_frames)
    for a0, a1 in skips:
        for b0, b1 in allows:
            if max(a0, b0) < min(a1, b1):
                raise ValueError(f"Skip range {(a0, a1)} overlaps allow-mismatch range {(b0, b1)}")
    return skips, allows


def contains(ranges: list[tuple[int, int]], frame: int) -> bool:
    index = bisect_right(ranges, (frame, float("inf"))) - 1
    return index >= 0 and frame < ranges[index][1]
