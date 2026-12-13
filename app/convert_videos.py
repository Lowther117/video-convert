#!/usr/bin/env python3
"""
convert_videos.py - make every video in a folder play on both Mac and Windows.

Target format (the one combination both QuickTime and Windows play out of the box):
    MP4 container, H.264 video (High profile, 8-bit yuv420p), AAC audio, faststart.

What it does
    * Walks the folder recursively and picks up every common video extension.
    * Probes each file with ffmpeg. If it is ALREADY H.264 8-bit + AAC it is just
      remuxed into MP4 (stream copy, lossless, seconds per file) - from MP4/MOV/M4V and
      also from MKV, TS/M2TS, FLV and 3GP, which is what most "wrong container" files are.
      If only the audio is wrong, the video is copied and only the audio is re-encoded.
      Anything else (HEVC/H.265, VP9, AV1, MPEG-2, WMV, DivX, 10-bit H.264, AVI etc.)
      is fully re-encoded. A copy that fails, or comes out a different length from the
      original, is thrown away and that file is re-encoded instead.
    * Writes the result to  <folder>/_Converted/  mirroring the original sub-folders,
      always as .mp4. Originals are never touched.
    * Finds ffmpeg on PATH; if it is missing it fetches one itself (Windows: gyan.dev
      static build into _ffmpeg\\ next to this script; Mac: Homebrew, falling back to a
      static build).

Usage
    python convert_videos.py "<folder>"            convert everything in that folder
    python convert_videos.py "<folder>" --force    redo files already in _Converted
    python convert_videos.py "<folder>" --crf 20   quality knob (lower = better/bigger, 18 default)
    python convert_videos.py "<folder>" --best     slower x264 preset (smaller file, same look)
    python convert_videos.py "<folder>" --cpu      never use the graphics card's encoder
    python convert_videos.py                       prompts for the folder path

Graphics card
    On Windows with an NVIDIA card, re-encodes use the card's H.264 encoder (NVENC),
    which is several times quicker than the processor. It is tried on a one-second
    test clip first; if it is missing or fails, or fails on a file, the processor
    (x264) is used. --best and --cpu always use the processor. On a Mac the
    processor is used: Apple's hardware encoder was measured slower than x264 on an
    M1, with bigger files that looked slightly worse.

Size guard
    Re-encodes are capped at roughly twice the source video bitrate (H.264 needs about
    that much to match HEVC), so a low-bitrate file - CCTV, screen recordings - can't
    balloon to many times its original size. Progress shows %, ETA and projected size.
"""

import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".avi", ".wmv", ".asf", ".flv", ".f4v", ".webm",
    ".mpg", ".mpeg", ".mpe", ".m2v", ".ts", ".m2ts", ".mts", ".vob", ".3gp", ".3g2",
    ".ogv", ".ogm", ".divx", ".rm", ".rmvb", ".dv", ".mxf", ".hevc", ".h264", ".264", ".265",
}
# Containers whose H.264 / AAC streams go into an MP4 as they are. AVI, WMV and raw
# .h264 are left out on purpose: their timestamps are too often missing or wrong, and a
# straight copy of those plays out of sync.
REMUX_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".flv", ".f4v", ".ts", ".m2ts", ".mts",
              ".3gp", ".3g2"}
OUTPUT_DIRNAME = "_Converted"
SCRIPT_DIR = Path(__file__).resolve().parent
TOOLS_DIR = SCRIPT_DIR / "_ffmpeg"
IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"

WIN_FFMPEG_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
MAC_FFMPEG_ZIP = "https://evermeet.cc/ffmpeg/getrelease/zip"
MAC_FFPROBE_ZIP = "https://evermeet.cc/ffmpeg/getrelease/ffprobe/zip"


# --------------------------------------------------------------------------- ffmpeg lookup
def _exe(name: str) -> str:
    return name + (".exe" if IS_WIN else "")


def _find_in_tools(name: str):
    if not TOOLS_DIR.exists():
        return None
    for p in TOOLS_DIR.rglob(_exe(name)):
        if p.is_file():
            return str(p)
    return None


def _download(url: str, dest: Path):
    print(f"  downloading {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def _unzip(zip_path: Path, into: Path):
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(into)
    zip_path.unlink(missing_ok=True)
    if not IS_WIN:
        for p in into.rglob("*"):
            if p.is_file() and p.name in ("ffmpeg", "ffprobe"):
                p.chmod(0o755)


def ensure_ffmpeg():
    """Return (ffmpeg_path, ffprobe_path_or_None), installing ffmpeg if needed."""
    ff = shutil.which("ffmpeg") or _find_in_tools("ffmpeg")
    fp = shutil.which("ffprobe") or _find_in_tools("ffprobe")
    if ff:
        return ff, fp

    print("ffmpeg not found - fetching it now (one-off).")
    if IS_MAC and shutil.which("brew"):
        print("  brew install ffmpeg")
        subprocess.run(["brew", "install", "ffmpeg"], check=False)
        ff = shutil.which("ffmpeg")
        fp = shutil.which("ffprobe")
        if ff:
            return ff, fp

    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    if IS_WIN:
        z = TOOLS_DIR / "ffmpeg.zip"
        _download(WIN_FFMPEG_ZIP, z)
        _unzip(z, TOOLS_DIR)
    elif IS_MAC:
        for url in (MAC_FFMPEG_ZIP, MAC_FFPROBE_ZIP):
            z = TOOLS_DIR / "dl.zip"
            _download(url, z)
            _unzip(z, TOOLS_DIR)
        for name in ("ffmpeg", "ffprobe"):
            p = TOOLS_DIR / name
            if p.exists():
                subprocess.run(["xattr", "-d", "com.apple.quarantine", str(p)],
                               capture_output=True)
    else:
        sys.exit("ffmpeg is not installed. Install it with your package manager and re-run.")

    ff = _find_in_tools("ffmpeg")
    fp = _find_in_tools("ffprobe")
    if not ff:
        sys.exit("Could not obtain ffmpeg automatically. Install it manually and re-run.")
    return ff, fp


# --------------------------------------------------------------------------- probing
def probe(ffmpeg: str, ffprobe, path: Path) -> dict:
    """Return {'vcodec','vprofile','pix_fmt','acodec','has_video','has_audio'}."""
    info = {"vcodec": None, "vprofile": "", "pix_fmt": "", "acodec": None,
            "acodecs": [], "has_video": False, "has_audio": False,
            "duration": None, "vbitrate": None, "abitrate": None}

    if ffprobe:
        try:
            out = subprocess.run(
                [ffprobe, "-v", "error", "-print_format", "json", "-show_streams",
                 "-show_format", str(path)],
                capture_output=True, text=True, timeout=60).stdout
            data = json.loads(out)
            fmt = data.get("format", {})
            info["duration"] = _num(fmt.get("duration"))
            for s in data.get("streams", []):
                if s.get("codec_type") == "video" and not info["has_video"]:
                    # skip embedded cover art
                    if s.get("disposition", {}).get("attached_pic"):
                        continue
                    info.update(has_video=True, vcodec=s.get("codec_name"),
                                vprofile=str(s.get("profile", "")), pix_fmt=s.get("pix_fmt", ""),
                                vbitrate=_num(s.get("bit_rate")))
                    info["duration"] = info["duration"] or _num(s.get("duration"))
                elif s.get("codec_type") == "audio":
                    info["acodecs"].append(s.get("codec_name"))
                    if not info["has_audio"]:
                        info.update(has_audio=True, acodec=s.get("codec_name"),
                                    abitrate=_num(s.get("bit_rate")))
            # No per-stream video bitrate (common in MKV/TS): work it out from file size.
            if not info["vbitrate"] and info["duration"]:
                total = _num(fmt.get("bit_rate")) or path.stat().st_size * 8 / info["duration"]
                info["vbitrate"] = max(total - (info["abitrate"] or 0), 0) or None
            return info
        except Exception:
            pass  # fall through to ffmpeg -i parsing

    err = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)],
                         capture_output=True, text=True, timeout=60).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        info["vbitrate"] = path.stat().st_size * 8 / info["duration"] if info["duration"] else None
    for line in err.splitlines():
        m = re.search(r"Stream #\d+:\d+.*?: Video: (\w+)(?: \(([^)]*)\))?.*?, (\w+)", line)
        if m and not info["has_video"]:
            info.update(has_video=True, vcodec=m.group(1).lower(),
                        vprofile=(m.group(2) or ""), pix_fmt=m.group(3))
            continue
        m = re.search(r"Stream #\d+:\d+.*?: Audio: (\w+)", line)
        if m:
            info["acodecs"].append(m.group(1).lower())
            if not info["has_audio"]:
                info.update(has_audio=True, acodec=m.group(1).lower())
    return info


def _num(v):
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def plan(path: Path, info: dict):
    """Decide copy/encode per stream. Returns (video_mode, audio_mode)."""
    video_ok = (
        info["vcodec"] == "h264"
        and info["pix_fmt"] in ("yuv420p", "yuvj420p")
        and "10" not in info["vprofile"]
        and "4:2:2" not in info["vprofile"]
        and "4:4:4" not in info["vprofile"]
    )
    container_ok = path.suffix.lower() in REMUX_EXTS
    # every audio track is kept, so every one of them has to be AAC for a copy
    audio_ok = all(c == "aac" for c in (info.get("acodecs") or [info["acodec"]])
                   if info["has_audio"])
    return ("copy" if (video_ok and container_ok) else "encode",
            "copy" if (audio_ok and container_ok) else "encode")


# --------------------------------------------------------------------------- conversion
MIN_CAP_KBPS = 600   # floor so a tiny-bitrate source still gets a watchable encode
HW_ENCODERS = [] if IS_MAC else ["h264_nvenc"]   # tried in order; the Mac's was slower than x264


def pick_encoder(ffmpeg: str, use_hw: bool, candidates=None) -> str:
    """The H.264 encoder to use: a graphics card's, if this ffmpeg has one and it
    encodes a one-second test clip here, else libx264 on the processor."""
    if not use_hw:
        return "libx264"
    try:
        listed = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                                text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return "libx264"
    for enc in (HW_ENCODERS if candidates is None else candidates):
        if f" {enc} " not in listed:
            continue
        try:
            r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                                "-i", "testsrc2=size=640x360:rate=30:duration=1",
                                "-c:v", enc, "-pix_fmt", "yuv420p", "-f", "null", "-"],
                               capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                return enc
        except (OSError, subprocess.SubprocessError):
            pass
    return "libx264"


def video_args(encoder: str, crf: int, preset: str) -> list:
    if encoder == "h264_nvenc":
        # constant quality like x264's CRF; NVENC's scale runs about one step coarser
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr",
                "-cq", str(max(crf + 1, 1)), "-b:v", "0", "-profile:v", "high"]
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high"]


def convert(ffmpeg: str, src: Path, dst: Path, vmode: str, amode: str, crf: int,
            info: dict, preset: str, encoder: str = "libx264") -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part.mp4")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats",
           "-progress", "pipe:1", "-y",
           "-i", str(src), "-map", "0:v:0", "-map", "0:a?", "-sn", "-dn",
           "-map_metadata", "0"]
    if vmode == "copy":
        cmd += ["-c:v", "copy"]
    else:
        # No forced -level: x264 picks the right one for the resolution (4.1 is too low
        # for 1440p/4K and only produced a mislabelled file).
        cmd += video_args(encoder, crf, preset) + ["-pix_fmt", "yuv420p",
                                                   "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
        if info.get("vbitrate"):
            cap = max(int(info["vbitrate"] * 2 / 1000), MIN_CAP_KBPS)
            cmd += ["-maxrate", f"{cap}k", "-bufsize", f"{cap * 2}k"]
            print(f"      bitrate cap {cap} kbps (source ~{info['vbitrate'] / 1000:.0f} kbps)")
    if amode == "copy":
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(tmp)]

    rc = run_with_progress(cmd, info.get("duration"))
    if rc != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False
    if vmode == "copy" and not _same_length(ffmpeg, tmp, info.get("duration")):
        print("      copy came out a different length from the original - not kept")
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(dst)
    return True


def _same_length(ffmpeg: str, out: Path, duration) -> bool:
    """A stream copy from a damaged or oddly timed file can finish without an error and
    still be short, or hours long. True when the copy runs as long as the source did
    (within 2 seconds or 2%), or when either length cannot be read."""
    if not duration:
        return True
    try:
        err = subprocess.run([ffmpeg, "-hide_banner", "-i", str(out)],
                             capture_output=True, text=True, timeout=60).stderr
    except (OSError, subprocess.SubprocessError):
        return True
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if not m:
        return True
    got = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return abs(got - duration) <= max(2.0, duration * 0.02)


def _hms(sec: float) -> str:
    sec = int(max(sec, 0))
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def run_with_progress(cmd, duration) -> int:
    """Run ffmpeg with -progress pipe:1 and draw one updating line: %, speed, ETA, size."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, bufsize=1)
    vals, t0, last = {}, time.time(), 0.0
    try:
        for line in proc.stdout:
            k, _, v = line.strip().partition("=")
            vals[k] = v
            if k != "progress":
                continue
            now = time.time()
            if now - last < 0.5 and v != "end":
                continue
            last = now
            done = (_num(vals.get("out_time_us")) or 0) / 1e6
            size = _num(vals.get("total_size")) or 0
            speed = vals.get("speed", "").strip() or "?"
            if duration and done > 0:
                frac = min(done / duration, 1.0)
                eta = (now - t0) * (1 - frac) / frac
                proj = size / frac
                msg = (f"      {frac * 100:5.1f}%  {_hms(done)} / {_hms(duration)}  "
                       f"speed {speed}  ETA {_hms(eta)}  "
                       f"size {human(size)} -> ~{human(proj)}")
            else:
                msg = f"      {_hms(done)}  speed {speed}  size {human(size)}"
            print("\r" + msg.ljust(100), end="", flush=True)
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait()
        print()
        raise
    print()
    return proc.returncode


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def main():
    args = [a for a in sys.argv[1:]]
    force = "--force" in args
    preset = "slow" if "--best" in args else "veryfast"
    use_hw = "--best" not in args and "--cpu" not in args
    crf = 18
    if "--crf" in args:
        i = args.index("--crf")
        try:
            crf = int(args[i + 1])
        except (IndexError, ValueError):
            sys.exit("--crf needs a number after it, for example --crf 20")
        del args[i:i + 2]
    args = [a for a in args if not a.startswith("--")]

    # A path ending in a backslash, quoted on the Windows command line ("D:\Videos\"), arrives
    # with the closing quote still on it.
    folder = Path(args[0].rstrip('"')).expanduser() if args else None
    if folder is None:
        raw = input("Folder of videos to convert: ").strip()
        folder = Path(raw.strip('"').strip("'")).expanduser()
        if not IS_WIN and not folder.is_dir() and "\\" in raw:
            # dragged into a Mac Terminal window: spaces and brackets arrive backslash-escaped
            try:
                folder = Path(shlex.split(raw)[0]).expanduser()
            except (ValueError, IndexError):
                pass
    folder = folder.resolve()
    if not folder.is_dir():
        sys.exit(f"Not a folder: {folder}")

    ffmpeg, ffprobe = ensure_ffmpeg()
    out_root = folder / OUTPUT_DIRNAME
    encoder = pick_encoder(ffmpeg, use_hw)

    files = sorted(
        p for p in folder.rglob("*")
        if p.is_file() and p.suffix.lower() in VIDEO_EXTS and out_root not in p.parents
    )
    if not files:
        sys.exit(f"No video files found under {folder}")

    print(f"\n{len(files)} video(s) found in {folder}")
    print(f"Output -> {out_root}")
    print("Re-encodes use " + ("the graphics card (NVIDIA NVENC)" if encoder == "h264_nvenc"
                               else "the processor (x264)") + "\n")

    # Two sources that differ only in extension (clip.mkv and clip.avi) would both become
    # clip.mp4, and the second would be skipped as already done. Give each of those its own
    # name instead: clip (mkv).mp4 and clip (avi).mp4.
    targets = {}
    for src in files:
        targets.setdefault(str(src.relative_to(folder).with_suffix("")).lower(), []).append(src)

    done = remuxed = encoded = skipped = failed = 0
    t0 = time.time()
    for i, src in enumerate(files, 1):
        rel = src.relative_to(folder)
        dst = out_root / rel.with_suffix(".mp4")
        if len(targets[str(rel.with_suffix("")).lower()]) > 1:
            dst = dst.with_name(f"{rel.stem} ({rel.suffix.lstrip('.').lower()}).mp4")
        if dst.exists() and not force:
            print(f"[{i}/{len(files)}] skip (exists)  {rel}")
            skipped += 1
            continue

        info = probe(ffmpeg, ffprobe, src)
        if not info["has_video"]:
            print(f"[{i}/{len(files)}] FAIL (no video stream)  {rel}")
            failed += 1
            continue
        vmode, amode = plan(src, info)
        label = ("remux" if vmode == "copy" and amode == "copy"
                 else "audio-only" if vmode == "copy"
                 else "re-encode")
        print(f"[{i}/{len(files)}] {label:10s} {rel}  "
              f"({info['vcodec']} {info['pix_fmt']} / {info['acodec'] or 'no audio'})")

        t1 = time.time()
        try:
            ok = convert(ffmpeg, src, dst, vmode, amode, crf, info, preset, encoder)
            if not ok and "copy" in (vmode, amode):
                # the quick way did not work for this file: do it the slow way
                print("      copying the streams failed - re-encoding instead")
                label = "re-encode"
                vmode, amode = "encode", "encode"
                ok = convert(ffmpeg, src, dst, vmode, amode, crf, info, preset, encoder)
            if not ok and vmode == "encode" and encoder != "libx264":
                print("      the graphics card could not encode this file - using the processor")
                ok = convert(ffmpeg, src, dst, vmode, amode, crf, info, preset, "libx264")
        except KeyboardInterrupt:
            (dst.with_name(dst.stem + ".part.mp4")).unlink(missing_ok=True)
            sys.exit("\nStopped - partial file removed.")
        if ok:
            print(f"      done in {time.time() - t1:.0f}s  "
                  f"{human(src.stat().st_size)} -> {human(dst.stat().st_size)}")
            done += 1
            if label == "remux":
                remuxed += 1
            else:
                encoded += 1
        else:
            print("      FAILED - see ffmpeg error above")
            failed += 1

    print(f"\nFinished in {(time.time() - t0) / 60:.1f} min: "
          f"{done} written ({remuxed} remuxed, {encoded} encoded), "
          f"{skipped} skipped, {failed} failed.")
    print(f"Converted files are in: {out_root}")


if __name__ == "__main__":
    main()
