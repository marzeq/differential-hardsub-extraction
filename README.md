# differential-hardsub-extraction

Extract burnt-in subtitles from matching clean and hardsubbed videos into a selectable PGS bitmap subtitle file (.sup). Uses frame differencing rather than OCR to preserve original subtitle styling, positioning and timing. The source videos are left untouched.

The videos need the same footage, timing, frame size, and frame rate. Check the extracted subtitles before relying on a full run; results can vary with the source material.

## When to use this

- You have clean and hardsubbed copies of the same episode or film, but no separate subtitle file.
- You want subtitles you can turn on and off while keeping their original appearance, including signs and custom typesetting.
- You want to combine the clean picture, audio tracks, and subtitles into one MKV without re-encoding the video or audio.

## Differential Extraction vs OCR extraction

| Criterion | Differential Extraction | OCR Extraction | Judgement |
| ---------- | ---------------------- | -------------- | -------- |
| Subtitle styling and positioning | Preserved | Lost | DE wins |
| Subtitle timing | Preserved | May be inaccurate | DE wins |
| Performance | Generally faster | Generally slower | DE wins |
| Subtitle language | Any | Only supported languages | DE wins |
| Artifacts/misreads/glitches | Possible visual artifacts | Possible OCR misreads | Neither is ideal |
| Source requirements | Clean and hardsubbed videos | Hardsubbed video only | OCR wins |
| Output format | PGS bitmap (.sup) | Text-based (.srt, .ass, etc.) | OCR wins on wider compatibility |
| Editability after extraction | More difficult | Easily editable | OCR wins |

### Mixed use

Of course, you can use both methods together, for example:

- Extract first with DE, then run OCR over that to try and minimise OCR misreads. This is especially useful for non-Latin scripts, or when the hardsubbed video has a lot of background noise or visual effects that confuse OCR.
- Extract speech subtitles with OCR, then extract signs and other non-speech subtitles with DE, then combine into one subtitle track.

## Setup

Install Python 3.10 or newer, FFmpeg, and ffprobe. From this repository, create and activate a virtual environment:

**Linux or macOS**

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Use

1. Open the ROI editor and draw boxes around every area where subtitles may appear:

   ```bash
   python roi_editor.py "hardsub.mp4"
   ```

   Scrub the timeline to check different scenes, then save the boxes as a `.roi.json` file. You can skip this step to scan the whole frame. The editor also lets you mark timeline ranges to skip or process despite a footage mismatch.

2. Extract the subtitles:

   ```bash
   python differential_hardsub_extraction.py extract "clean.mp4" "hardsub.mp4" \
     --roi-file "my-video.roi.json" --out "subtitles.sup"
   ```

   Omit `--roi-file` if you did not create one. The full videos are processed by default. A compatible GPU is used automatically when available; otherwise the app uses the CPU.

   Try `--edge-cleanup` if you see glitches or missing pixels in the output.

   Extraction stops and reports the exact timestamp and frame number if the footage differs too much. Add a skip or allow range in the editor, then rerun.

3. Add the subtitles and desired audio tracks to an MKV without re-encoding:

   ```bash
   ffmpeg -i "clean.mp4" -i "hardsub.mp4" -i "subtitles.sup" \
     -map 0:v:0 -map 0:a:0 -map 1:a:0 -map 2:s:0 -c copy "final.mkv"
   ```

   Adjust the audio `-map` entries for your files. The example includes the first audio track from each video.

For source checks, short review runs, device setup, and tuning options, see [ADVANCED.md](ADVANCED.md).

## Performance

Tested on my 9070 XT + 9600X using GPU acceleration I got these results on a variety of sources:

| Resolution | Edge cleanup? | On allowed mismatches? | While skipping? | FPS | 
| ---------- | ------------- | ---------------------- | --------------- | --- | 
| 1080p | No | No | --- | 100-120 |
| 1080p | Yes | No | --- | 80-90 |
| 1080p | No | Yes | --- | 30-40 |
| 1080p | Yes | Yes | --- | 20-30 |
| 1080p | --- | --- | Yes | 300-400 |

Under typical conditions, a 24 minute source might take aroujnd 5-7 minutes depending on various conditions and whether edge cleanup is used.

An approximately eight-hour source was processed in around two hours with edge cleanup enabled, demonstrating sustained performance on long-form sources.

Minimising ROI sizes and skipping irrelevant footage can significantly improve performance. The ROI editor can help optimise both, I enourage you to
use it as tightly as possible to improve performance and reduce visual artifacts.
