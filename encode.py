"""Animation encoders: GIF, animated WebP, WebM (VP9 with alpha).

WebM goes through ffmpeg via a stdin rawvideo pipe — avoids writing per-frame
PNGs to disk when encoding thousands of CELs.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Sequence

from PIL import Image


_FFMPEG: str | None = None


def have_ffmpeg() -> bool:
    global _FFMPEG
    if _FFMPEG is None:
        _FFMPEG = shutil.which("ffmpeg") or ""
    return bool(_FFMPEG)


def save_gif(
    p_frames: Sequence[Image.Image],
    out_path: Path,
    duration_ms: int,
    transparent_index: int | None,
) -> None:
    """P-mode frames preserving the 8-bit palette (no color loss vs raw CEL)."""
    kwargs = dict(
        save_all=True,
        append_images=list(p_frames[1:]),
        duration=max(20, duration_ms),
        loop=0,
        optimize=False,
        disposal=2,
    )
    if transparent_index is not None:
        kwargs["transparency"] = transparent_index
    p_frames[0].save(out_path, format="GIF", **kwargs)


def save_webp(rgba_frames: Sequence[Image.Image], out_path: Path, duration_ms: int) -> None:
    """Animated WebP with alpha. Lossless mode keeps pixels bit-exact."""
    first = rgba_frames[0]
    first.save(
        out_path,
        format="WebP",
        save_all=True,
        append_images=list(rgba_frames[1:]),
        duration=max(20, duration_ms),
        loop=0,
        lossless=True,
        method=4,
    )


def _ffmpeg_pipe(cmd: list[str], rgba_frames: Sequence[Image.Image], label: str) -> None:
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for img in rgba_frames:
            if img.mode != "RGBA":
                img = img.convert("RGBA")
            proc.stdin.write(img.tobytes())
        proc.stdin.close()
    except BrokenPipeError:
        pass
    _stderr = proc.stderr.read() if proc.stderr else b""
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(
            f"ffmpeg {label} failed (rc={rc}): {_stderr.decode(errors='replace').strip()}"
        )


def save_webm_vp9(
    rgba_frames: Sequence[Image.Image],
    out_path: Path,
    duration_ms: int,
    *,
    crf: int = 20,
) -> None:
    """VP9 WebM with alpha. NOTE: player support for VP9 alpha is limited to
    Chrome/Firefox; most desktop players render these as opaque. Use MOV
    (ProRes 4444) via save_mov_prores instead for universal alpha playback."""
    if not have_ffmpeg():
        raise RuntimeError("ffmpeg not on PATH; can't write WebM")

    w, h = rgba_frames[0].size
    fps = max(1, int(round(1000.0 / max(20, duration_ms))))
    cmd = [
        _FFMPEG or "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
        "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
        "-b:v", "0", "-crf", str(crf),
        "-auto-alt-ref", "0", "-row-mt", "1", "-threads", "0", "-speed", "4",
        "-metadata:s:v:0", "alpha_mode=1",
        str(out_path),
    ]
    _ffmpeg_pipe(cmd, rgba_frames, "vp9")


def save_mov_prores(
    rgba_frames: Sequence[Image.Image],
    out_path: Path,
    duration_ms: int,
) -> None:
    """ProRes 4444 in MOV with true alpha. Large but plays everywhere (VLC,
    Windows Photos, QuickTime, DaVinci, Premiere, mpv…). Pixel format is
    yuva444p10le — 10-bit color + alpha, visually lossless for 8-bit sources."""
    if not have_ffmpeg():
        raise RuntimeError("ffmpeg not on PATH; can't write MOV")

    w, h = rgba_frames[0].size
    fps = max(1, int(round(1000.0 / max(20, duration_ms))))
    cmd = [
        _FFMPEG or "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
        "-c:v", "prores_ks", "-profile:v", "4444",
        "-pix_fmt", "yuva444p10le",
        "-vendor", "apl0",
        "-qscale:v", "9",  # 9 = visually lossless; lower = larger/better
        str(out_path),
    ]
    _ffmpeg_pipe(cmd, rgba_frames, "prores")


def transcode_webm_to_mov(webm_path: Path, mov_path: Path) -> None:
    """Convert an existing VP9-alpha WebM to ProRes 4444 MOV in one ffmpeg
    call. Used to fix up files produced by older runs of this tool."""
    if not have_ffmpeg():
        raise RuntimeError("ffmpeg not on PATH")
    cmd = [
        _FFMPEG or "ffmpeg", "-y", "-loglevel", "error",
        "-vcodec", "libvpx-vp9",
        "-i", str(webm_path),
        "-c:v", "prores_ks", "-profile:v", "4444",
        "-pix_fmt", "yuva444p10le",
        "-vendor", "apl0",
        "-qscale:v", "9",
        str(mov_path),
    ]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"transcode failed: {result.stderr.decode(errors='replace').strip()}"
        )
