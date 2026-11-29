# Advanced use

## Check the sources

```bash
python differential_hardsub_extraction.py inspect "clean.mp4" "hardsub.mp4"
```

This reports both files' metadata and checks frame size, average frame rate, and duration compatibility. It cannot prove pixel alignment. Review a short extraction when source alignment is uncertain.

Extraction stops at the first substantial footage mismatch. The error reports the timestamp, zero-based source frame number, and frame pair within the current run. The default limit is 5% of sampled pixels outside the ROI boxes; change it with `--max-background-difference-ratio`, or set it to `1` to disable the check globally. If an ROI covers the whole frame, the check samples the whole frame instead.

Use the editor's timeline to add exceptions. You can jump by timestamp or source frame number and step by a frame or 1, 5, or 10 seconds. Set range boundaries using timestamps or frame numbers:

- **Skip:** emit blank subtitle frames in the range at their original timestamps. An active subtitle ends when the range begins.
- **Allow mismatch:** continue extracting in the range, even when the footage differs. The result may contain false graphics.

Ranges are stored in the same `.roi.json` file as the boxes. Their end frame is exclusive, and overlapping ranges are rejected:

```json
{
  "rois": [[300, 820, 1620, 1050]],
  "skip_frames": [[0, 2160]],
  "allow_mismatch_frames": [[5000, 5100]]
}
```

Progress and the final report count frames skipped by ranges and mismatches processed through allow ranges.

## ROI files

The browser editor opens with `python roi_editor.py "hardsub.mp4"`. Scrub the timeline, draw multiple boxes, and save or reopen an ROI JSON file. If your browser does not offer a native save picker, it downloads the file. You can also pass `--roi X0,Y0,X1,Y1` repeatedly to `extract`, which overrides `--roi-file`.

An ROI file contains pixel coordinates:

```json
{"rois": [[300, 820, 1620, 1050], [300, 30, 1620, 260]]}
```

Each box is `[x0, y0, x1, y1]`, within the frame. Boxes cannot overlap. If no ROI is supplied, the full frame is scanned. Files ending in `.roi.json` are ignored by Git.

## Devices

`--device auto` is the default. It uses a compatible GPU when a CUDA or ROCm build of PyTorch is installed and the GPU is accessible; otherwise it uses the CPU. Install a matching build using the [PyTorch installer](https://pytorch.org/get-started/locally/). Use `--device cpu` to force CPU, or `--device gpu` to require GPU and fail if unavailable.

The completion report identifies the selected backend and reports GPU memory use when applicable. GPU use is not necessarily faster for every source or ROI arrangement, so compare short runs if speed matters.

For white subtitles with black outlines, the extractor combines information across frames to recover pixels hidden against similar background colors.

## Edge detection and cleanup pass

Add `--edge-cleanup` to fill small gaps inside letters, remove isolated edge specks, and discard accumulated white pixels where the current hardsub frame is dark. This optional pass can slightly thicken thin strokes, so compare a short sample before using it for a full video.

## Short review runs

`--start` and `--duration` limit extraction to a segment. They are optional; normal extraction processes the full videos.

```bash
python differential_hardsub_extraction.py extract "clean.mp4" "hardsub.mp4" \
  --roi-file "my-video.roi.json" --start 03:37:30 --duration 10 \
  --out "review.sup" --work-dir "review" \
  --comparison --diagnostics-every 24
```

`--work-dir` is only needed for diagnostics, a comparison video, or a segment cache. It stores a manifest and subtitle images for review. `--cache` also requires `--duration` and stores lossless copies of the selected segment to speed up parameter experiments. Use `extract --help` to see all tuning options.

## Current limitations

Subtitle pixels and transparency are inferred from two encoded videos, so the result may differ slightly from the burned-in image, especially at soft edges or over changing backgrounds. The `.sup` format stores bitmap subtitles, which preserves visual typesetting but may limit color and transparency precision. Full-video extraction has not yet been validated end to end; review a short segment first.
