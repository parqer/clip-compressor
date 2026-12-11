"""Core logic: probe a clip, plan a size-targeted encode, run two-pass libx264.

Usable on its own from a terminal:  py compress.py "clip.mp4" [--size 20] [--out DIR]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

# Aim under the limit so container overhead / encoder drift can't push us over.
SAFETY_MARGIN = 0.96
MUX_OVERHEAD = 0.98          # share of the bit budget left after mp4 overhead
MIN_VIDEO_KBPS = 150         # below this the output is unwatchable -> refuse
BPP_FLOOR = 0.035            # bits per pixel per frame below which we drop resolution
RESOLUTION_LADDER = (1080, 720, 480)   # short-side sizes to step down through
X264_PRESET = "medium"
MAX_RETRIES = 2              # re-encodes if the result still lands over the limit

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _ffmpeg_exe(name: str) -> str:
    # In the packaged exe, ffmpeg/ffprobe are bundled under <bundle>/ffmpeg/.
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        bundled = Path(bundle) / "ffmpeg" / f"{name}.exe"
        if bundled.exists():
            return str(bundled)
    exe = shutil.which(name)
    if not exe:
        raise RuntimeError(f"{name} was not found. Install FFmpeg (e.g. 'winget install ffmpeg') "
                           "and make sure it's on PATH.")
    return exe


@dataclass
class Probe:
    path: Path
    duration: float
    size: int
    width: int
    height: int
    fps: float
    audio_tracks: int


@dataclass
class Plan:
    target_bytes: int        # the hard limit the user asked for
    skip_reason: str         # non-empty -> don't encode
    video_kbps: int
    audio_kbps: int
    out_w: int
    out_h: int
    quality: str
    est_bytes: int


def probe(path: str | os.PathLike) -> Probe:
    path = Path(path)
    out = subprocess.run(
        [_ffmpeg_exe("ffprobe"), "-v", "error", "-show_entries",
         "format=duration,size:stream=codec_type,width,height,avg_frame_rate,r_frame_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, creationflags=NO_WINDOW,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "ffprobe failed")
    data = json.loads(out.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise RuntimeError("No video stream found.")
    fmt = data.get("format", {})

    def rate(s: str) -> float:
        try:
            n, d = s.split("/")
            return float(n) / float(d) if float(d) else 0.0
        except (ValueError, AttributeError):
            return 0.0

    fps = rate(video.get("avg_frame_rate", "")) or rate(video.get("r_frame_rate", "")) or 30.0
    return Probe(
        path=path,
        duration=float(fmt.get("duration") or 0),
        size=int(fmt.get("size") or path.stat().st_size),
        width=int(video["width"]),
        height=int(video["height"]),
        fps=fps,
        audio_tracks=sum(1 for s in streams if s.get("codec_type") == "audio"),
    )


def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def plan(p: Probe, target_mb: float, video_kbps_override: Optional[int] = None) -> Plan:
    target_bytes = int(target_mb * 1_000_000)

    def skipped(reason: str) -> Plan:
        return Plan(target_bytes, reason, 0, 0, p.width, p.height, "", p.size)

    if p.duration <= 0:
        return skipped("Can't read clip length")
    if p.size <= target_bytes:
        return skipped("Already under target")

    budget_kbps = target_bytes * SAFETY_MARGIN * 8 / p.duration / 1000
    if p.audio_tracks == 0:
        audio_kbps = 0
    elif budget_kbps >= 1000:
        audio_kbps = 128
    elif budget_kbps >= 500:
        audio_kbps = 96
    else:
        audio_kbps = 64
    video_kbps = int(budget_kbps * MUX_OVERHEAD - audio_kbps)
    if video_kbps_override is not None:
        video_kbps = video_kbps_override
    if video_kbps < MIN_VIDEO_KBPS:
        return skipped("Too long for this size")

    # Pick the largest resolution (source, then down the ladder) that still
    # gets enough bits per pixel. Works on the short side so portrait clips behave.
    short, long_ = min(p.width, p.height), max(p.width, p.height)
    candidates = [short] + [h for h in RESOLUTION_LADDER if h < short]
    chosen = candidates[-1]
    for c in candidates:
        scaled_long = long_ * c / short
        if video_kbps * 1000 / (c * scaled_long * p.fps) >= BPP_FLOOR:
            chosen = c
            break
    s_short, s_long = _even(chosen), _even(long_ * chosen / short)
    out_w, out_h = (s_long, s_short) if p.width >= p.height else (s_short, s_long)

    bpp = video_kbps * 1000 / (out_w * out_h * p.fps)
    quality = ("Great" if bpp >= 0.08 else "Good" if bpp >= 0.05
               else "OK" if bpp >= BPP_FLOOR else "Rough")
    est = int((video_kbps + audio_kbps) * 1000 / 8 * p.duration / MUX_OVERHEAD)
    return Plan(target_bytes, "", video_kbps, audio_kbps, out_w, out_h, quality, est)


def output_path(src: Path, dest_dir: Optional[Path]) -> Path:
    folder = dest_dir or src.parent
    out = folder / f"{src.stem}_compressed.mp4"
    n = 2
    while out.exists():
        out = folder / f"{src.stem}_compressed ({n}).mp4"
        n += 1
    return out


class Cancelled(Exception):
    pass


class Encoder:
    """Runs one clip through two-pass x264. cancel() may be called from another thread."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def _run(self, args: list[str], duration: float,
             on_progress: Callable[[float], None]) -> None:
        if self._cancelled:
            raise Cancelled()
        self._proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=NO_WINDOW,
        )
        # stderr is read on a side thread so it can't fill its pipe and stall ffmpeg.
        err_lines: list[str] = []
        import threading
        t = threading.Thread(target=lambda: err_lines.extend(self._proc.stderr), daemon=True)
        t.start()
        for line in self._proc.stdout:
            if line.startswith("out_time_us=") and duration > 0:
                try:
                    us = int(line.split("=", 1)[1])
                    on_progress(min(1.0, us / 1_000_000 / duration))
                except ValueError:
                    pass
        self._proc.wait()
        t.join(timeout=2)
        if self._cancelled:
            raise Cancelled()
        if self._proc.returncode != 0:
            raise RuntimeError("".join(err_lines[-15:]).strip() or "ffmpeg failed")

    def encode(self, p: Probe, pl: Plan, out: Path,
               on_progress: Callable[[str, float], None] = lambda s, f: None) -> int:
        """Encode; returns the final size in bytes. Re-encodes at a lower bitrate if over."""
        ffmpeg = _ffmpeg_exe("ffmpeg")
        workdir = Path(tempfile.mkdtemp(prefix="clipcompressor_"))
        passlog = str(workdir / "pass")
        attempt_plan = pl
        try:
            for attempt in range(MAX_RETRIES + 1):
                vf = f"[0:v:0]scale={attempt_plan.out_w}:{attempt_plan.out_h}:flags=lanczos,format=yuv420p[v]"
                common = ["-c:v", "libx264", "-preset", X264_PRESET,
                          "-b:v", f"{attempt_plan.video_kbps}k", "-passlogfile", passlog]
                head = [ffmpeg, "-y", "-hide_banner", "-nostats", "-progress", "pipe:1",
                        "-i", str(p.path)]
                label = "" if attempt == 0 else f" (retry {attempt})"

                self._run(head + ["-filter_complex", vf, "-map", "[v]"] + common
                          + ["-pass", "1", "-an", "-f", "null", os.devnull],
                          p.duration, lambda f: on_progress(f"Pass 1/2{label}", f * 0.5))

                if p.audio_tracks >= 2:
                    ins = "".join(f"[0:a:{i}]" for i in range(p.audio_tracks))
                    graph = f"{vf};{ins}amix=inputs={p.audio_tracks}:normalize=0[a]"
                    audio_map = ["-map", "[a]"]
                elif p.audio_tracks == 1:
                    graph, audio_map = vf, ["-map", "0:a:0"]
                else:
                    graph, audio_map = vf, []
                audio_codec = (["-c:a", "aac", "-b:a", f"{attempt_plan.audio_kbps}k", "-ac", "2"]
                               if p.audio_tracks else [])
                self._run(head + ["-filter_complex", graph, "-map", "[v]"] + audio_map + common
                          + ["-pass", "2"] + audio_codec + ["-movflags", "+faststart", str(out)],
                          p.duration, lambda f: on_progress(f"Pass 2/2{label}", 0.5 + f * 0.5))

                size = out.stat().st_size
                if size <= pl.target_bytes or attempt == MAX_RETRIES:
                    return size
                # Over the limit: scale the video bitrate down by how far over we were.
                new_kbps = int(attempt_plan.video_kbps * pl.target_bytes / size * 0.95)
                attempt_plan = plan(p, pl.target_bytes / 1_000_000, video_kbps_override=new_kbps)
                if attempt_plan.skip_reason:
                    return size
        except Cancelled:
            if out.exists():
                out.unlink()
            raise
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return out.stat().st_size


def human(n: float) -> str:
    return f"{n / 1_000_000:.1f} MB"


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Compress a clip to fit under a size limit.")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--size", type=float, default=20, help="target size in MB (default 20)")
    ap.add_argument("--out", type=Path, default=None, help="output folder (default: next to clip)")
    a = ap.parse_args()
    for f in a.files:
        p = probe(f)
        pl = plan(p, a.size)
        print(f"{p.path.name}: {p.width}x{p.height} @ {p.fps:.0f}fps, {p.duration:.1f}s, "
              f"{human(p.size)}, {p.audio_tracks} audio track(s)")
        if pl.skip_reason:
            print(f"  skipped: {pl.skip_reason}")
            continue
        print(f"  plan: {pl.out_w}x{pl.out_h}, video {pl.video_kbps}k + audio {pl.audio_kbps}k, "
              f"est {human(pl.est_bytes)}, quality {pl.quality}")
        out = output_path(p.path, a.out)
        last = [""]

        def prog(stage: str, frac: float) -> None:
            msg = f"  {stage}: {frac * 100:5.1f}%"
            if msg != last[0]:
                print(msg, end="\r", flush=True)
                last[0] = msg

        size = Encoder().encode(p, pl, out, prog)
        print(f"\n  -> {out}  ({human(size)})")


if __name__ == "__main__":
    main()
