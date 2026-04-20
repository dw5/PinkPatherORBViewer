# PinkPatherORBViewer

A Python data viewer and asset extractor for the two OxCart Runtime games:

- **Pink Panther: Passport to Peril** (1996) — `PPTP.ORB` + `PPTP.BRO`
- **Pink Panther: Hokus Pokus Pink** (1998) — `HPP.ORB`

Both games store every scene, actor animation, voice clip, and dialogue string
inside a single `.ORB` container plus (for Peril) a `.BRO` sidecar. This tool
parses those containers, walks the MFC-style serialized game-object tree, and
can preview or bulk-extract every asset inside.

No affiliation with MGM, Wanderlust Interactive, BMG Interactive, or ScummVM.
The container and serialization reverse-engineering follows ScummVM's
`engines/pink/` source.

## What it does

- **Parse the ORB container** — header, object directory, per-object resource
  tables, optional `.BRO` sidecar lookup.
- **Deserialize the full game graph** — all 51 C++ classes (PinkEngine → Module
  → GamePage → Actor → Action, plus handlers, sequencers, conditions,
  side-effects, walk managers, inventory). Outputs a browsable tree or JSON.
- **Decode CEL animations** — the proprietary FLC variant used for every
  sprite frame. Handles FLI_COLOR256, FLI_LC, FLI_BRUN, FLI_COPY, FLI_BLACK,
  FLI_SS2 subchunks and a prefix-chunk center offset. Transparent pixel index
  is read from the first frame (matches engine behaviour in
  `cel_decoder.cpp:175-177`).
- **Export animations** to four formats:
  - **PNG** (single-frame CELs, lossless RGBA)
  - **animated GIF** (8-bit palette preserved)
  - **animated WebP** (lossless RGBA, ideal for browsers/image viewers)
  - **ProRes 4444 MOV** (true alpha, plays in VLC, mpv, QuickTime, Windows
    Photos, Premiere, DaVinci — universal support)
  - VP9 WebM with alpha is *opt-in* (`--webm`) because its alpha only renders
    in Chrome/Firefox.
- **Handle audio variants** — WAV passthrough; `.VOX` and `.MUS` are RIFF/WAVE
  under non-standard extensions, so they're saved as `<name>.vox.wav` and
  `<name>.mus.wav` to open in any media player.
- **Text resources** — dialogue/body `.TXT` files are extracted as-is.
- **GUI browser** — a Tkinter window with the object tree on the left,
  resource list in the middle, and live CEL previews (with a playback button
  + frame slider), audio info + Play, or text viewer on the right.

## Requirements

- Python 3.10+
- [Pillow](https://pypi.org/project/Pillow/) 10+ (image I/O, animated GIF/WebP)
- [ffmpeg](https://ffmpeg.org/) on `PATH` (only if you want MOV or WebM output)

Windows users get audio playback via `winsound`; other platforms currently
have no in-app playback, but every sound is written to disk as a standard WAV
so any media player works.

## Install

```
git clone <repo> PinkPatherORBViewer
cd PinkPatherORBViewer
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
# ffmpeg for MOV/WebM:  https://www.gyan.dev/ffmpeg/builds/  (add to PATH)
```

Verify ffmpeg is reachable:

```
ffmpeg -version
```

## Usage

Invoke from the parent directory of this package:

```
cd ..
python -m PinkPatherORBViewer <subcommand> [args]
```

### CLI reference

| Command | Purpose |
|---|---|
| `info <orb>` | Show container header (version, timestamp, table size). |
| `objects <orb> [--filter REGEX]` | List top-level ObjectDescription entries. |
| `resources <orb> <obj>` | List every resource inside an object (name, size, BRO flag). |
| `show <orb> <obj> [--depth N] [--lenient]` | Deserialize an object and pretty-print the full tree. Auto-detects PinkGame / Module / GamePage payloads. |
| `json <orb> <obj>` | Same as `show` but as JSON. |
| `extract <orb> <obj> <res> <out>` | Dump a single resource's raw bytes. |
| `extract-all <orb> <obj> <dir>` | Extract every resource for one object, with decoders applied. |
| `extract-everything <orb> <dir>` | Loop every ORB object with resources, one subdir each. |
| `cel <orb> <obj> <res> <dir>` | Decode a single CEL to PNG/GIF/WebP/MOV. |
| `webm-to-mov <dir>` | Walk a tree, transcode every `.webm` to ProRes 4444 `.mov` (useful for data produced with older versions of this tool). |
| `gui` | Launch the Tkinter asset browser. |

### Format flags (for `extract-all`, `extract-everything`, `cel`)

| Flag | Effect |
|---|---|
| `--bro PATH` | Point to a `.BRO` sidecar (required for Peril resources flagged `inBro`). |
| `--raw-only` | Skip all CEL decoding; pass bytes through verbatim. |
| `--no-gif` | Skip animated GIF. |
| `--no-webp` | Skip animated WebP. |
| `--no-mov` | Skip ProRes MOV. |
| `--webm` | Additionally write VP9 WebM alpha (Chrome/Firefox only). |
| `--keep-raw-cel` | Also keep the raw `.CEL` bytes alongside decoded outputs. |

## Examples

Quickly inspect an ORB:

```
python -m PinkPatherORBViewer info HPP.ORB
python -m PinkPatherORBViewer objects HPP.ORB --filter "(?i)lake|pink"
python -m PinkPatherORBViewer show HPP.ORB PinkGame
python -m PinkPatherORBViewer show HPP.ORB Lake --depth 4
```

Extract one level with every animation format, using the Peril BRO:

```
python -m PinkPatherORBViewer extract-all PPTP.ORB TheRiceFarm out/ --bro PERIL/pptp.bro
```

Extract **everything** from both games:

```
python -m PinkPatherORBViewer extract-everything HPP.ORB extracted/HPP
python -m PinkPatherORBViewer extract-everything PPTP.ORB extracted/PPTP --bro PERIL/pptp.bro
```

(Expect roughly 20 min for HPP → ~1.4 GB and 30 min for PPTP → ~2 GB at
default settings.)

Launch the browser (auto-discovers `HPP.ORB`, `PPTP.ORB`, and the BRO sidecar
in the current directory):

```
python -m PinkPatherORBViewer gui
```

![gui screenshot placeholder — object tree on left, resource list in middle,
CEL preview with frame slider + audio/text preview on the right]

## File format notes

### ORB container (`file.cpp:26-122`)

```
offset size  field
0      4     magic 'ORB\0'  (big-endian)
4      2     minor version  (LE, must be 0)
6      2     major version  (LE, must be 2)
8      4     timestamp      (LE, non-zero)
12     4     table offset   (LE)
16     4     table size     (count)

table of ObjectDescription (32 bytes each, sorted by name case-insensitive):
  char[16] name
  uint32   objects_offset      ; start of the serialized object payload
  uint32   objects_count       ; unused by engine
  uint32   resources_offset    ; start of this object's ResourceDescription table
  uint32   resources_count
```

Per-object `ResourceDescription` entries (26 bytes each):

```
char[16] name
uint32   offset      ; absolute offset in ORB (or BRO if in_bro=1)
uint32   size
uint16   in_bro      ; bool - read from PPTP.BRO sidecar when set
```

### BRO sidecar (`file.cpp:124-137`)

12-byte header (`'BRO\0'`, minor=0, major=1, timestamp) then a flat blob.
Resources with `in_bro=1` are located by their `ResourceDescription.offset`
from byte 0 of the BRO.

### Object serialization (`archive.cpp:211-283`)

A per-tag MFC-style scheme. Each serialized object starts with `uint16 tag`:

| tag | meaning |
|---|---|
| `0x0000` | null object |
| `0xFFFF` | new class definition — `uint16 schema`, `uint16 size`, `size` bytes of class name (first byte is an MFC prefix; strip it). Append new instance to the object+class maps *twice* (matching the engine's "basically a hack" at `archive.cpp:259-263`). |
| `tag & 0x8000 == 0` | back-reference: return `_obj_map[tag]`, do not call `deserialize()` |
| `tag & 0x8000 != 0` | class-copy: allocate a new instance of `_cls_map[tag & ~0x8000]`, append to maps, then continue with the instance's `deserialize()` |

Strings are Pascal-style (`uint8 length` + raw bytes, no NUL), cp1252.

### CEL frames (`cel_decoder.cpp`)

Autodesk FLC with a Pink-specific prefix chunk at byte 0x80 carrying a
`center_x`, `center_y` pair used for sprite anchoring. Frames use the standard
FLC chunk types; 8-bit color depth is required. Transparent pixel index is the
colour of the first pixel of frame 0.

## Module layout

```
PinkPatherORBViewer/
  __init__.py      # package root
  __main__.py      # enables `python -m PinkPatherORBViewer`
  orb.py           # container parser (ObjectDescription, ResourceDescription, OrbFile, BroFile)
  archive.py       # MFC-style class-tag deserializer
  classes.py       # all 51 per-class field readers
  viewer.py        # load_root + tree printer + JSON exporter
  resources.py     # resource locator + extract_all, CEL -> PNG/GIF/WebP/MOV
  cel.py           # FLC subset decoder
  encode.py        # ffmpeg wrappers for MOV + WebM
  postprocess.py   # `webm-to-mov` converter
  cli.py           # argparse CLI
  gui.py           # Tkinter asset browser
  requirements.txt
```

## Credits

- **ScummVM team** — the `engines/pink/` implementation is the reference this
  tool ports from. See https://github.com/scummvm/scummvm.
- **Wanderlust Interactive** — original developer of both Pink Panther
  point-and-click games; engine internally branded "OxCart Runtime".
- **BMG Interactive** — original publisher.

## License

GPL-3.0-or-later, matching the ScummVM engine code this tool was derived from.
