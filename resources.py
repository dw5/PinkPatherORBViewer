"""Resource extraction + per-type export helpers.

Engine parity: resource_mgr.cpp reads the per-object ResourceDescription table,
then looks up resources by name (case-insensitive). When a resource has
inBro=true, the byte blob lives in the sidecar .BRO rather than the ORB.

Export rules:
    .CEL with 1 frame  -> .png
    .CEL with N frames -> .gif + .webp + .mov (ProRes 4444, if ffmpeg present)
                          WebM (VP9 alpha) is opt-in via the --webm flag since
                          its alpha channel only renders in Chrome/Firefox; use
                          MOV for universal alpha playback (VLC, mpv, editors).
    .VOX, .MUS         -> saved as <name>.<ext>.wav. Both are full RIFF/WAVE
                          containers (mono, 22050 Hz, 8-bit PCM) shipped under
                          non-standard extensions. Appending .wav makes them
                          openable in any audio app.
    .WAV               -> .wav passthrough.
    everything else    -> raw passthrough with original name.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from PIL import Image

from .orb import OrbFile, ResourceDescription


class ResourceLocator:
    """Locates and reads a resource from an ORB plus an optional BRO sidecar."""

    def __init__(self, orb: OrbFile, bro_path: str | Path | None = None):
        self.orb = orb
        self._bro_fh = None
        if bro_path is not None:
            bro_path = Path(bro_path)
            self._bro_fh = bro_path.open("rb")
            magic = self._bro_fh.read(4)
            if magic != b"BRO\0":
                raise ValueError(f"{bro_path} is not a BRO file")
            self._bro_fh.read(8)  # skip version + timestamp; payload is at 12

    def close(self) -> None:
        if self._bro_fh is not None:
            self._bro_fh.close()
            self._bro_fh = None

    def read(self, desc: ResourceDescription) -> bytes:
        if desc.in_bro:
            if self._bro_fh is None:
                raise RuntimeError(
                    f"resource {desc.name!r} is in .BRO but no bro path was provided"
                )
            self._bro_fh.seek(desc.offset)
            return self._bro_fh.read(desc.size)
        return self.orb.read_resource(desc)


def extract_all(
    orb: OrbFile,
    obj_name: str,
    out_dir: Path,
    *,
    bro_path: Path | None = None,
    decode_cel: bool = True,
    formats: tuple[str, ...] = ("gif", "webp", "mov"),
    keep_raw_cel: bool = False,
    locator: ResourceLocator | None = None,
    progress_cb=None,
) -> dict[str, int]:
    """Extract every resource for ``obj_name`` into ``out_dir``.

    ``formats`` controls which animated formats get written for multi-frame CELs
    (single-frame CELs always become PNG). Pass an empty tuple to skip animated
    output entirely.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    obj = orb.get_object(obj_name)
    table = orb.read_resource_table(obj)
    owned_locator = locator is None
    if owned_locator:
        locator = ResourceLocator(orb, bro_path=bro_path)
    counts: dict[str, int] = {
        "raw": 0,
        "png": 0,
        "gif": 0,
        "webp": 0,
        "webm": 0,
        "mov": 0,
        "vox": 0,
        "mus": 0,
        "skipped_bro": 0,
        "cel_failed": 0,
    }

    try:
        for idx, desc in enumerate(table):
            if progress_cb is not None:
                progress_cb(idx, len(table), desc.name)
            try:
                data = locator.read(desc)
            except RuntimeError:
                counts["skipped_bro"] += 1
                continue

            lname = desc.name.lower()

            if lname.endswith(".cel"):
                if keep_raw_cel:
                    (out_dir / desc.name).write_bytes(data)
                if decode_cel:
                    try:
                        sub_counts = _export_cel(data, out_dir, desc.name, formats=formats)
                        for k, v in sub_counts.items():
                            counts[k] = counts.get(k, 0) + v
                    except Exception as e:
                        counts["cel_failed"] += 1
                        print(f"  CEL decode failed for {obj_name}/{desc.name}: {e}")
                continue

            if lname.endswith((".vox", ".mus")):
                # Pink VOX / MUS files are full RIFF/WAVE containers disguised
                # under non-standard extensions (sound.cpp:32 notes VOX). Append
                # .wav so audio apps pick them up.
                (out_dir / (desc.name + ".wav")).write_bytes(data)
                counts["vox" if lname.endswith(".vox") else "mus"] += 1
                continue

            # Everything else: passthrough under the original name.
            (out_dir / desc.name).write_bytes(data)
            counts["raw"] += 1
    finally:
        if owned_locator:
            locator.close()

    return counts


def _export_cel(
    data: bytes,
    out_dir: Path,
    res_name: str,
    *,
    formats: tuple[str, ...],
) -> dict[str, int]:
    from . import cel  # lazy import
    from . import encode

    counts: dict[str, int] = {"png": 0, "gif": 0, "webp": 0, "webm": 0, "mov": 0}
    anim = cel.decode(data)
    stem = res_name.rsplit(".", 1)[0]

    # Single-frame CEL -> PNG only.
    if anim.frame_count <= 1:
        rgba = anim.to_images()
        if rgba:
            rgba[0].save(out_dir / f"{stem}.png")
            counts["png"] += 1
        return counts

    # Multi-frame: build both P-mode (for GIF, preserves palette) and RGBA
    # (for WebP/WebM, needed for alpha).
    p_frames: list[Image.Image] = []
    rgba_frames: list[Image.Image] = []
    for cf in anim.frames:
        p = Image.frombytes("P", (anim.width, anim.height), cf.pixels)
        p.putpalette(list(cf.palette[:768]))
        p_frames.append(p)
        rgba = p.convert("RGBA")
        if anim.transparent_index is not None:
            pixels = cf.pixels
            ti = anim.transparent_index
            data_rgba = bytearray(rgba.tobytes())
            for i in range(0, len(data_rgba), 4):
                if pixels[i // 4] == ti:
                    data_rgba[i + 3] = 0
            rgba = Image.frombytes("RGBA", (anim.width, anim.height), bytes(data_rgba))
        rgba_frames.append(rgba)

    duration = max(20, anim.frame_delay_ms or 71)

    if "gif" in formats:
        try:
            encode.save_gif(p_frames, out_dir / f"{stem}.gif", duration, anim.transparent_index)
            counts["gif"] += 1
        except Exception as e:
            print(f"  GIF failed for {res_name}: {e}")
    if "webp" in formats:
        try:
            encode.save_webp(rgba_frames, out_dir / f"{stem}.webp", duration)
            counts["webp"] += 1
        except Exception as e:
            print(f"  WebP failed for {res_name}: {e}")
    if "mov" in formats and encode.have_ffmpeg():
        try:
            encode.save_mov_prores(rgba_frames, out_dir / f"{stem}.mov", duration)
            counts["mov"] += 1
        except Exception as e:
            print(f"  MOV failed for {res_name}: {e}")
    if "webm" in formats and encode.have_ffmpeg():
        try:
            encode.save_webm_vp9(rgba_frames, out_dir / f"{stem}.webm", duration)
            counts["webm"] += 1
        except Exception as e:
            print(f"  WebM failed for {res_name}: {e}")

    return counts
