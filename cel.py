"""CEL (Pink's FLC variant) decoder.

Ports the subset of engines/pink/cel_decoder.cpp + Autodesk FLI/FLC handling
needed to render the 8-bit indexed frames. Transparent colour is the first
pixel of frame 0 (cel_decoder.cpp:175-177).

Chunk reference:
    0xAF11  FLI file (not used by Pink)
    0xAF12  FLC file
    0xF100  prefix chunk (contains 0x0003 CEL_DATA subchunk with center)
    0xF1FA  frame chunk
        0x0004  FLI_COLOR256 (8-bit palette, packed)
        0x0007  FLI_SS2      (delta words - ignored; pre-FLC)
        0x000B  FLI_COLOR    (6-bit palette - rare)
        0x000C  FLI_LC       (line-compressed delta frame)
        0x000D  FLI_BLACK    (fill frame with 0)
        0x000F  FLI_BRUN     (byte run-length, full frame)
        0x0010  FLI_COPY     (uncompressed full frame)
        0x0012  FLI_PSTAMP   (postage stamp - skipped)
"""
from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from typing import Iterable

from PIL import Image  # type: ignore

FLC_MAGIC = 0xAF12
PREFIX_CHUNK = 0xF100
FRAME_CHUNK = 0xF1FA

FLI_COLOR256 = 4
FLI_SS2 = 7
FLI_COLOR = 11
FLI_LC = 12
FLI_BLACK = 13
FLI_BRUN = 15
FLI_COPY = 16
FLI_PSTAMP = 18

CEL_DATA = 3  # subchunk inside prefix


@dataclass
class CelFrame:
    index: int
    pixels: bytes  # width*height 8-bit indices
    palette: bytes  # 768 bytes RGB (may be unchanged from previous frame)
    delay_ms: int


@dataclass
class CelAnimation:
    width: int
    height: int
    frame_count: int
    frame_delay_ms: int
    center_x: int = 0
    center_y: int = 0
    transparent_index: int | None = None
    frames: list[CelFrame] = field(default_factory=list)

    def to_images(self) -> list[Image.Image]:
        """Return one PIL RGBA image per frame. Transparent index -> alpha 0."""
        out: list[Image.Image] = []
        for f in self.frames:
            palette = list(f.palette[:768])
            img = Image.frombytes("P", (self.width, self.height), f.pixels)
            img.putpalette(palette)
            rgba = img.convert("RGBA")
            if self.transparent_index is not None:
                data = bytearray(rgba.tobytes())
                ti = self.transparent_index
                for i in range(0, len(data), 4):
                    if f.pixels[i // 4] == ti:
                        data[i + 3] = 0
                rgba = Image.frombytes("RGBA", (self.width, self.height), bytes(data))
            out.append(rgba)
        return out


class _Reader:
    __slots__ = ("buf", "pos")

    def __init__(self, data: bytes | memoryview, pos: int = 0):
        self.buf = memoryview(data)
        self.pos = pos

    def u8(self) -> int:
        v = self.buf[self.pos]
        self.pos += 1
        return v

    def i8(self) -> int:
        v = struct.unpack_from("<b", self.buf, self.pos)[0]
        self.pos += 1
        return v

    def u16(self) -> int:
        v = struct.unpack_from("<H", self.buf, self.pos)[0]
        self.pos += 2
        return v

    def i16(self) -> int:
        v = struct.unpack_from("<h", self.buf, self.pos)[0]
        self.pos += 2
        return v

    def u32(self) -> int:
        v = struct.unpack_from("<I", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def take(self, n: int) -> memoryview:
        v = self.buf[self.pos : self.pos + n]
        self.pos += n
        return v

    def seek(self, pos: int) -> None:
        self.pos = pos


def decode(data: bytes) -> CelAnimation:
    r = _Reader(data)

    # File header (128 bytes), partial parse.
    _size = r.u32()
    magic = r.u16()
    if magic != FLC_MAGIC:
        raise ValueError(f"not a FLC: magic 0x{magic:04x}")

    frame_count = r.u16()
    width = r.u16()
    height = r.u16()
    depth = r.u16()
    if depth != 8:
        raise ValueError(f"only 8-bit CELs supported (got {depth})")
    _flags = r.u16()
    frame_delay = r.u32()  # ms, typically

    # cel_decoder.cpp:127-135: offsets live at byte 80.
    r.seek(80)
    offset_frame1 = r.u32()
    offset_frame2 = r.u32()

    anim = CelAnimation(
        width=width,
        height=height,
        frame_count=frame_count,
        frame_delay_ms=frame_delay,
    )

    # Prefix chunk (optional). Appears between the 128-byte header and frame 1.
    if offset_frame1 > 0x80:
        r.seek(0x80)
        _sz = r.u32()
        typ = r.u16()
        if typ == PREFIX_CHUNK:
            sub_sz = r.u32()
            sub_typ = r.u16()
            if sub_typ == CEL_DATA:
                r.u16()  # pad/reserved
                anim.center_x = r.u16()
                anim.center_y = r.u16()

    # Decode frames sequentially.
    current_pixels = bytearray(width * height)
    current_palette = bytearray(768)
    delay_ms = frame_delay

    r.seek(offset_frame1)
    for idx in range(frame_count):
        chunk_start = r.pos
        chunk_size = r.u32()
        chunk_type = r.u16()
        if chunk_type != FRAME_CHUNK:
            # Skip unknown container; try next.
            r.seek(chunk_start + chunk_size)
            continue
        sub_count = r.u16()
        # 8 bytes of per-frame fields (delay, etc) then subchunks:
        delay_override = r.u16()
        if delay_override:
            delay_ms = delay_override
        r.u16()  # reserved
        r.u16()  # width override (unused)
        r.u16()  # height override (unused)

        next_chunk = chunk_start + chunk_size
        for _ in range(sub_count):
            sc_start = r.pos
            sc_size = r.u32()
            sc_type = r.u16()
            sc_end = sc_start + sc_size
            try:
                _apply_subchunk(r, sc_type, current_pixels, current_palette, width, height)
            except Exception:
                # Jump past on decode failure so we can still emit the frame.
                pass
            r.seek(sc_end)

        anim.frames.append(
            CelFrame(
                index=idx,
                pixels=bytes(current_pixels),
                palette=bytes(current_palette),
                delay_ms=delay_ms,
            )
        )
        r.seek(next_chunk)

    if anim.frames:
        anim.transparent_index = anim.frames[0].pixels[0]

    return anim


def _apply_subchunk(
    r: _Reader,
    sc_type: int,
    pixels: bytearray,
    palette: bytearray,
    width: int,
    height: int,
) -> None:
    if sc_type == FLI_COLOR256:
        _decode_palette(r, palette, shift=0)
    elif sc_type == FLI_COLOR:
        _decode_palette(r, palette, shift=2)
    elif sc_type == FLI_BLACK:
        for i in range(len(pixels)):
            pixels[i] = 0
    elif sc_type == FLI_COPY:
        raw = r.take(width * height)
        pixels[:] = bytes(raw)
    elif sc_type == FLI_BRUN:
        _decode_brun(r, pixels, width, height)
    elif sc_type == FLI_LC:
        _decode_lc(r, pixels, width)
    elif sc_type == FLI_SS2:
        _decode_ss2(r, pixels, width)
    elif sc_type == FLI_PSTAMP:
        pass  # skip the postage stamp
    else:
        pass  # unknown -> skip


def _decode_palette(r: _Reader, palette: bytearray, *, shift: int) -> None:
    """FLI_COLOR256 / FLI_COLOR decoder.

    Format: uint16 packet_count, then packets of
       uint8 skip_count, uint8 copy_count (0 -> 256), copy_count*3 RGB bytes
    FLI_COLOR (type 11) uses 0-63 values and needs a <<2 shift.
    """
    packets = r.u16()
    pal_idx = 0
    for _ in range(packets):
        pal_idx += r.u8()
        n = r.u8()
        if n == 0:
            n = 256
        for _p in range(n):
            rv = r.u8()
            gv = r.u8()
            bv = r.u8()
            if shift:
                rv = (rv << shift) & 0xFF
                gv = (gv << shift) & 0xFF
                bv = (bv << shift) & 0xFF
            base = pal_idx * 3
            palette[base] = rv
            palette[base + 1] = gv
            palette[base + 2] = bv
            pal_idx += 1


def _decode_brun(r: _Reader, pixels: bytearray, width: int, height: int) -> None:
    """FLI_BRUN: first-frame RLE. Per line: uint8 discarded packet-count,
    then packets until width pixels written. Packet: int8 count -
      negative -> |count| literal bytes, positive -> count repeats of next byte."""
    for y in range(height):
        r.u8()  # packet count hint - ignored (BRUN actually tells us width by scanning)
        x = 0
        row = y * width
        while x < width:
            count = r.i8()
            if count < 0:
                n = -count
                raw = r.take(n)
                pixels[row + x : row + x + n] = bytes(raw)
                x += n
            else:
                b = r.u8()
                for i in range(count):
                    pixels[row + x + i] = b
                x += count


def _decode_lc(r: _Reader, pixels: bytearray, width: int) -> None:
    """FLI_LC: line-compressed delta. uint16 skip_lines, uint16 change_lines,
    then per line: uint8 packet_count, packets of
        uint8 col_skip, int8 count
            negative -> |count| repeats of next byte
            positive -> count literal bytes."""
    skip_lines = r.u16()
    change_lines = r.u16()
    y = skip_lines
    for _ in range(change_lines):
        packets = r.u8()
        x = 0
        row = y * width
        for _p in range(packets):
            col_skip = r.u8()
            x += col_skip
            count = r.i8()
            if count < 0:
                n = -count
                b = r.u8()
                for i in range(n):
                    pixels[row + x + i] = b
                x += n
            else:
                raw = r.take(count)
                pixels[row + x : row + x + count] = bytes(raw)
                x += count
        y += 1


def _decode_ss2(r: _Reader, pixels: bytearray, width: int) -> None:
    """FLI_SS2: delta word-oriented. Rare in Pink but included for completeness.

    Format header: uint16 total_lines. Each iteration reads a word whose top
    bits encode either a line skip (0xC000), a last-pixel override (0x8000),
    a packet sequence for that line, or a terminator (0x0000 with count 0).
    """
    total_lines = r.u16()
    y = 0
    lines_left = total_lines
    while lines_left > 0:
        w = r.u16()
        flag = w & 0xC000
        if flag == 0xC000:  # skip lines
            skip = (-struct.unpack("<h", struct.pack("<H", w))[0]) & 0xFFFF
            y += skip
            continue
        if flag == 0x8000:  # set last pixel of current line
            pixels[y * width + width - 1] = w & 0xFF
            continue
        # Normal: w is packet count
        packets = w
        x = 0
        row = y * width
        for _ in range(packets):
            col_skip = r.u8()
            x += col_skip
            count = r.i8()
            if count < 0:
                n = -count
                b0 = r.u8()
                b1 = r.u8()
                for i in range(n):
                    pixels[row + x + 2 * i] = b0
                    pixels[row + x + 2 * i + 1] = b1
                x += 2 * n
            else:
                raw = r.take(count * 2)
                pixels[row + x : row + x + count * 2] = bytes(raw)
                x += count * 2
        y += 1
        lines_left -= 1
