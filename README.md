# Video Converter

> **Where things are.** The files you double-click are here at the top. The program itself is in the `app` folder. Commands and file names mentioned below are run from, or found in, the `app` folder unless they say otherwise.

Makes every video in a folder play on both Mac and Windows, with nothing extra installed on either.

Drop a folder on it and you get a `_Converted` folder alongside the originals, every file as MP4 / H.264 (High profile, 8-bit) / AAC / faststart. That is the one combination QuickTime, Apple TV, Windows Media Player, Films & TV and every browser play out of the box. HEVC is converted too, because Windows needs a paid extension for it.

It is not a blind re-encode. Each file is probed first:

- already H.264 8-bit + AAC in MP4/MOV, MKV, TS/M2TS, FLV or 3GP → remuxed only (lossless, seconds). A copy that fails or comes out a different length is thrown away and the file is re-encoded instead
- H.264 video but the wrong audio (AC3, MP3, Opus, …) → video copied, audio re-encoded
- anything else (HEVC, VP9, AV1, MPEG-2, WMV, DivX, 10-bit, AVI, …) → re-encoded at CRF 18

Originals are never touched. Subtitle and data tracks are dropped. Odd frame sizes are rounded to even so the encoder does not refuse them. Re-running skips files already converted. Two files that differ only in their extension (`clip.mkv` and `clip.avi`) come out as `clip (mkv).mp4` and `clip (avi).mp4`, so neither replaces the other.

## Run

**Windows** – drag the video folder onto `convert-windows.bat`, or double-click it and paste the path.

**Mac** – once: `chmod +x convert-mac.command`, then double-click it (or run it with the folder as an argument).

**Any terminal**

```
python app/convert_videos.py "<folder>"
python app/convert_videos.py "<folder>" --crf 22    # smaller files (18 default, lower = better)
python app/convert_videos.py "<folder>" --force     # redo files already in _Converted
python app/convert_videos.py "<folder>" --best      # slower encode: smaller file, same look
python app/convert_videos.py "<folder>" --cpu       # never use the graphics card's encoder
```

**Graphics card.** On Windows with an NVIDIA card, files that need re-encoding go through the card's H.264 encoder (NVENC), which is several times quicker than the processor. It is tried on a one-second test clip first, and if it is missing, fails, or fails on a particular file, the processor (x264) does the work instead, so no graphics card is needed. `--best` and `--cpu` always use the processor. On a Mac the processor is used: on an M1, Apple's hardware encoder took 38 s for four minutes of 1080p against 30-33 s for x264, with bigger files that looked slightly worse. The NVENC path has not been timed by the author yet.

Needs Python 3.8+ and ffmpeg. If ffmpeg is not on the PATH the script fetches it once: on Windows the gyan.dev static build into `_ffmpeg\` next to the script; on Mac through Homebrew, falling back to a static build. No pip packages, standard library only. The Windows launcher installs Python with winget if it is missing.

## Files

| File | What it is |
|---|---|
| `app/convert_videos.py` | the converter (Mac, Windows, Linux) |
| `convert-windows.bat` | double-click / drag-and-drop launcher for Windows |
| `convert-mac.command` | double-click launcher for Mac |

## Licence

MIT No Attribution – see `LICENSE`.
