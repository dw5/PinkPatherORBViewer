"""Tkinter GUI asset browser.

Layout (left-to-right panes):
  [ Objects tree ]  [ Resource list ]  [ Preview + details + tree dump ]

Selecting an object in the tree loads its resource table into the middle pane
and (lazily) its deserialized object tree into the bottom of the right pane.
Selecting a resource previews it:
    .CEL/.cel   -> image (with frame slider for animations)
    .WAV/.VOX   -> audio info + Play button (winsound on Windows)
    other       -> hex-ish header dump

Usage: ``python pinkview.py gui`` (auto-discovers HPP.ORB, PPTP.ORB, BROs).
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Optional

from PIL import Image, ImageTk  # type: ignore

from . import cel as celmod
from .archive import PinkObject
from .classes import load_game_page, load_module, load_pink_game
from .orb import ObjectDescription, OrbFile, ResourceDescription
from .resources import ResourceLocator
from .viewer import _ordered_attrs


# ---------------------------------------------------------------------- helpers


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n/1024:.1f} KB"
    return f"{n/1024/1024:.1f} MB"


_PLAYBACK_TEMP: Optional[Path] = None


def _play_wave(data: bytes) -> None:
    """Async playback via a temp file. winsound won't accept SND_MEMORY|SND_ASYNC
    together, so we write to disk and use SND_FILENAME|SND_ASYNC. The temp file
    is overwritten on each call and cleaned up on interpreter exit."""
    global _PLAYBACK_TEMP
    try:
        import winsound  # type: ignore
    except Exception as e:
        raise RuntimeError(f"audio playback unsupported on this OS ({e})")

    if _PLAYBACK_TEMP is None:
        fd, name = tempfile.mkstemp(prefix="pinkview_", suffix=".wav")
        os.close(fd)
        _PLAYBACK_TEMP = Path(name)
        import atexit

        atexit.register(lambda p=_PLAYBACK_TEMP: p.unlink(missing_ok=True))
    _PLAYBACK_TEMP.write_bytes(data)
    winsound.PlaySound(str(_PLAYBACK_TEMP), winsound.SND_FILENAME | winsound.SND_ASYNC)


def _stop_wave() -> None:
    try:
        import winsound  # type: ignore

        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass


# ---------------------------------------------------------------- orb registry


@dataclass
class OrbHandle:
    path: Path
    orb: OrbFile
    bro_path: Optional[Path] = None
    short: str = ""

    def locator(self) -> ResourceLocator:
        return ResourceLocator(self.orb, bro_path=self.bro_path)


def _auto_discover(base: Path) -> list[OrbHandle]:
    """Find ORBs in the current dir and try to pair each with a BRO sidecar."""
    handles: list[OrbHandle] = []
    # Top-level ORBs first.
    for orb_name in ("HPP.ORB", "PPTP.ORB"):
        p = base / orb_name
        if not p.exists():
            continue
        bro = None
        # Match the engine's rule: only Peril uses the BRO (pink.cpp:102-108).
        if orb_name.upper().startswith("PPTP"):
            candidates = [
                base / "PPTP.BRO",
                base / "PERIL" / "pptp.bro",
                base / "PERIL" / "PPTP.BRO",
            ]
            for c in candidates:
                if c.exists():
                    bro = c
                    break
        orb = OrbFile(p)
        orb.open()
        handles.append(OrbHandle(path=p, orb=orb, bro_path=bro, short=orb_name))
    return handles


# ------------------------------------------------------------------ main window


class PinkViewer(tk.Tk):
    def __init__(self, handles: list[OrbHandle]):
        super().__init__()
        self.title("pinkview — Pink Panther .ORB browser")
        self.geometry("1400x900")
        self.handles = handles
        self._image_ref: Optional[ImageTk.PhotoImage] = None  # keep a ref
        self._current_anim: Optional[celmod.CelAnimation] = None
        self._current_frames: list[Image.Image] = []  # pre-rendered once per CEL
        self._current_resource_bytes: Optional[bytes] = None
        self._current_resource_name: str = ""
        self._current_orb: Optional[OrbHandle] = None
        self._loaded_object_cache: dict[tuple[str, str], PinkObject] = {}
        self._playing: bool = False
        self._play_after_id: Optional[str] = None

        self._build_ui()
        self._populate_objects()

    # ---------------------------------------------------------------- UI setup

    def _build_ui(self) -> None:
        top = ttk.Frame(self, padding=4)
        top.pack(fill=tk.X)
        ttk.Label(top, text="Filter objects:").pack(side=tk.LEFT)
        self.obj_filter_var = tk.StringVar()
        self.obj_filter_var.trace_add("write", lambda *_: self._populate_objects())
        ttk.Entry(top, textvariable=self.obj_filter_var, width=30).pack(side=tk.LEFT, padx=4)
        ttk.Label(top, text="Filter resources:").pack(side=tk.LEFT, padx=(16, 0))
        self.res_filter_var = tk.StringVar()
        self.res_filter_var.trace_add("write", lambda *_: self._refresh_resource_list())
        ttk.Entry(top, textvariable=self.res_filter_var, width=30).pack(side=tk.LEFT, padx=4)
        ttk.Button(top, text="Open ORB...", command=self._open_orb_dialog).pack(side=tk.RIGHT)

        main = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        main.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        # ---- Left: object tree
        left = ttk.Frame(main)
        self.obj_tree = ttk.Treeview(left, columns=("kind", "res"), show="tree headings")
        self.obj_tree.heading("#0", text="Object")
        self.obj_tree.heading("kind", text="Kind")
        self.obj_tree.heading("res", text="Res")
        self.obj_tree.column("#0", width=240)
        self.obj_tree.column("kind", width=80, anchor=tk.W)
        self.obj_tree.column("res", width=50, anchor=tk.E)
        vsb = ttk.Scrollbar(left, orient="vertical", command=self.obj_tree.yview)
        self.obj_tree.configure(yscrollcommand=vsb.set)
        self.obj_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.LEFT, fill=tk.Y)
        self.obj_tree.bind("<<TreeviewSelect>>", self._on_object_select)
        main.add(left, weight=1)

        # ---- Middle: resource list
        mid = ttk.Frame(main)
        self.res_tree = ttk.Treeview(mid, columns=("size", "bro"), show="tree headings")
        self.res_tree.heading("#0", text="Resource")
        self.res_tree.heading("size", text="Size")
        self.res_tree.heading("bro", text="BRO")
        self.res_tree.column("#0", width=200)
        self.res_tree.column("size", width=80, anchor=tk.E)
        self.res_tree.column("bro", width=40, anchor=tk.CENTER)
        vsb2 = ttk.Scrollbar(mid, orient="vertical", command=self.res_tree.yview)
        self.res_tree.configure(yscrollcommand=vsb2.set)
        self.res_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb2.pack(side=tk.LEFT, fill=tk.Y)
        self.res_tree.bind("<<TreeviewSelect>>", self._on_resource_select)
        main.add(mid, weight=1)

        # ---- Right: preview + object tree dump
        right = ttk.PanedWindow(main, orient=tk.VERTICAL)
        self._build_preview(right)
        self._build_object_dump(right)
        main.add(right, weight=2)

        # Status bar
        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(self, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W).pack(
            fill=tk.X, side=tk.BOTTOM
        )

    def _build_preview(self, parent: ttk.PanedWindow) -> None:
        frame = ttk.LabelFrame(parent, text="Preview", padding=4)
        top = ttk.Frame(frame)
        top.pack(fill=tk.X)
        self.preview_info = tk.StringVar(value="(select a resource)")
        ttk.Label(top, textvariable=self.preview_info, anchor=tk.W, justify=tk.LEFT).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Button(top, text="Save As...", command=self._save_current_resource).pack(side=tk.RIGHT)
        ttk.Button(top, text="Play", command=self._play_current_resource).pack(
            side=tk.RIGHT, padx=4
        )

        # Content holder: exactly one child visible at a time (canvas or text).
        self._content = ttk.Frame(frame)
        self._content.pack(fill=tk.BOTH, expand=True, pady=(4, 0))
        # Checkered background so transparency is visible.
        self.image_canvas = tk.Canvas(self._content, bg="#606060", highlightthickness=0)
        self.image_canvas.pack(fill=tk.BOTH, expand=True)

        # Frame slider + playback controls for animations.
        frame_nav = ttk.Frame(frame)
        frame_nav.pack(fill=tk.X, pady=(4, 0))
        self.play_btn = ttk.Button(frame_nav, text="▶", width=3, command=self._toggle_play)
        self.play_btn.pack(side=tk.LEFT)
        self.frame_slider = ttk.Scale(
            frame_nav, orient=tk.HORIZONTAL, from_=0, to=0, command=self._on_frame_change
        )
        self.frame_slider.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        self.frame_label = ttk.Label(frame_nav, text="frame 0 / 0", width=16)
        self.frame_label.pack(side=tk.LEFT, padx=4)

        # Text viewer lives in the same _content holder; packed on demand.
        self.text_preview = tk.Text(
            self._content, wrap=tk.WORD, font=("Consolas", 10)
        )

        parent.add(frame, weight=3)

    def _build_object_dump(self, parent: ttk.PanedWindow) -> None:
        frame = ttk.LabelFrame(parent, text="Deserialized object tree", padding=4)
        self.dump_text = tk.Text(frame, wrap=tk.NONE, height=14, font=("Consolas", 9))
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.dump_text.yview)
        hsb = ttk.Scrollbar(frame, orient="horizontal", command=self.dump_text.xview)
        self.dump_text.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.dump_text.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        parent.add(frame, weight=1)

    # ------------------------------------------------------------- object tree

    def _populate_objects(self) -> None:
        q = self.obj_filter_var.get().strip().lower()
        self.obj_tree.delete(*self.obj_tree.get_children(""))
        for h in self.handles:
            root = self.obj_tree.insert(
                "", "end", iid=f"orb::{h.short}", text=h.short, values=("ORB", len(h.orb.objects))
            )
            # Try to group by module once (lazy: we attempt a PinkGame load to
            # know module names; pages are placed under their owning module).
            module_names, page_to_module = self._classify_objects(h)
            # Build tree: ORB -> Modules -> Pages ; leftover objects at bottom.
            placed: set[str] = set()
            for mod_name in module_names:
                mod_desc = _safe_desc(h.orb, mod_name)
                mod_iid = f"obj::{h.short}::{mod_name}"
                if mod_desc is None:
                    # Module entry not in directory (rare) — still show as a placeholder.
                    if q and q not in mod_name.lower():
                        continue
                    self.obj_tree.insert(
                        root, "end", iid=mod_iid, text=mod_name, values=("Module", "—")
                    )
                else:
                    if q and q not in mod_name.lower():
                        continue
                    self.obj_tree.insert(
                        root,
                        "end",
                        iid=mod_iid,
                        text=mod_name,
                        values=("Module", mod_desc.resources_count),
                    )
                    placed.add(mod_name.lower())
                for page_name in page_to_module.get(mod_name, []):
                    placed.add(page_name.lower())
                    page_desc = _safe_desc(h.orb, page_name)
                    if page_desc is None:
                        continue
                    if q and q not in page_name.lower() and q not in mod_name.lower():
                        continue
                    self.obj_tree.insert(
                        mod_iid,
                        "end",
                        iid=f"obj::{h.short}::{page_name}",
                        text=page_name,
                        values=("Page", page_desc.resources_count),
                    )
            # Everything else (unclassified) in an "Other" bucket.
            other_iid = f"other::{h.short}"
            other_added = False
            for desc in h.orb.objects:
                if desc.name.lower() in placed or desc.name == "PinkGame":
                    continue
                if q and q not in desc.name.lower():
                    continue
                if not other_added:
                    self.obj_tree.insert(
                        root, "end", iid=other_iid, text="(other)", values=("", "")
                    )
                    other_added = True
                self.obj_tree.insert(
                    other_iid,
                    "end",
                    iid=f"obj::{h.short}::{desc.name}",
                    text=desc.name,
                    values=("?", desc.resources_count),
                )
            self.obj_tree.item(root, open=True)

    def _classify_objects(self, h: OrbHandle) -> tuple[list[str], dict[str, list[str]]]:
        """Resolve the PinkGame root to list modules, then each module to list its
        pages. Silent-fail and return empty if the root can't be parsed (e.g. a
        corrupted / unexpected-format file)."""
        from .viewer import load_root

        module_names: list[str] = []
        page_to_module: dict[str, list[str]] = {}
        try:
            pink_game, _ = load_root(h.orb, "PinkGame", lenient=True)
            for m in pink_game.__dict__.get("modules", []):
                if isinstance(m, PinkObject):
                    module_names.append(m.__dict__.get("name", ""))
        except Exception:
            return module_names, page_to_module

        for mod_name in module_names:
            try:
                mod, _ = load_root(h.orb, mod_name, lenient=True)
                pages = [p.__dict__.get("name", "") for p in mod.__dict__.get("pages", []) if isinstance(p, PinkObject)]
                page_to_module[mod_name] = pages
            except Exception:
                continue
        return module_names, page_to_module

    # ----------------------------------------------------------- select events

    def _on_object_select(self, _event=None) -> None:
        sel = self.obj_tree.selection()
        if not sel:
            return
        iid = sel[0]
        if not iid.startswith("obj::"):
            return
        _, short, obj_name = iid.split("::", 2)
        handle = next((h for h in self.handles if h.short == short), None)
        if handle is None:
            return
        self._current_orb = handle
        try:
            desc = handle.orb.get_object(obj_name)
        except KeyError:
            self.status_var.set(f"object {obj_name} not found")
            return

        self._current_object_desc = desc
        self._current_object_name = obj_name
        self._refresh_resource_list()
        self._dump_object_tree(handle, obj_name)
        self.status_var.set(
            f"{short}:{obj_name} — payload @ 0x{desc.objects_offset:08x}, "
            f"{desc.resources_count} resources"
        )

    def _refresh_resource_list(self) -> None:
        self.res_tree.delete(*self.res_tree.get_children(""))
        if self._current_orb is None:
            return
        try:
            table = self._current_orb.orb.read_resource_table(self._current_object_desc)
        except Exception as e:
            self.status_var.set(f"resource table error: {e}")
            return
        q = self.res_filter_var.get().strip().lower()
        for r in table:
            if q and q not in r.name.lower():
                continue
            self.res_tree.insert(
                "",
                "end",
                iid=f"res::{r.name}",
                text=r.name,
                values=(_fmt_size(r.size), "Y" if r.in_bro else ""),
                tags=(r.name,),  # we'll use this for lookup
            )
        self._current_res_table = table

    def _on_resource_select(self, _event=None) -> None:
        sel = self.res_tree.selection()
        if not sel or self._current_orb is None:
            return
        iid = sel[0]
        res_name = iid[len("res::") :]
        desc = next((r for r in self._current_res_table if r.name == res_name), None)
        if desc is None:
            return

        locator = self._current_orb.locator()
        try:
            data = locator.read(desc)
        except RuntimeError as e:
            self.preview_info.set(str(e))
            self.image_canvas.delete("all")
            return
        finally:
            locator.close()
        self._current_resource_bytes = data
        self._current_resource_name = desc.name

        lname = desc.name.lower()
        if lname.endswith(".cel"):
            self._preview_cel(data, desc)
        elif lname.endswith((".wav", ".vox")):
            self._preview_wave(data, desc)
        elif lname.endswith(".txt"):
            self._preview_text(data, desc)
        else:
            self._preview_binary(data, desc)

    # --------------------------------------------------------------- previews

    def _preview_cel(self, data: bytes, desc: ResourceDescription) -> None:
        self._stop_playback()
        self._hide_text_preview()
        try:
            anim = celmod.decode(data)
        except Exception as e:
            self.preview_info.set(f"{desc.name}: CEL decode failed — {e}")
            self.image_canvas.delete("all")
            self._current_anim = None
            self._current_frames = []
            return
        self._current_anim = anim
        # Render all frames once; scrubbing then becomes a constant-time lookup.
        self._current_frames = anim.to_images()
        self.preview_info.set(
            f"{desc.name}  {anim.width}×{anim.height}  {anim.frame_count} frame(s)  "
            f"delay {anim.frame_delay_ms} ms  center ({anim.center_x}, {anim.center_y})  "
            f"transparent idx {anim.transparent_index}"
        )
        self.frame_slider.configure(from_=0, to=max(0, anim.frame_count - 1))
        self.frame_slider.set(0)
        self._show_frame(0)
        # Auto-start playing if there's more than one frame.
        if anim.frame_count > 1:
            self._start_playback()

    def _on_frame_change(self, val: str) -> None:
        if self._current_anim is None or not self._current_frames:
            return
        try:
            idx = int(float(val))
        except ValueError:
            return
        # Manual scrubbing cancels auto-play.
        if self._playing:
            self._stop_playback()
        self._show_frame(idx)

    def _show_frame(self, idx: int) -> None:
        anim = self._current_anim
        if anim is None or not self._current_frames:
            return
        idx = max(0, min(idx, anim.frame_count - 1))
        img = self._current_frames[idx]
        self.frame_label.configure(text=f"frame {idx + 1} / {anim.frame_count}")
        self._draw_image(img)

    # --------- CEL auto-play loop

    def _toggle_play(self) -> None:
        if self._playing:
            self._stop_playback()
        else:
            self._start_playback()

    def _start_playback(self) -> None:
        anim = self._current_anim
        if anim is None or anim.frame_count < 2:
            return
        self._playing = True
        self.play_btn.configure(text="⏸")
        self._tick_playback()

    def _stop_playback(self) -> None:
        self._playing = False
        self.play_btn.configure(text="▶")
        if self._play_after_id is not None:
            try:
                self.after_cancel(self._play_after_id)
            except Exception:
                pass
            self._play_after_id = None

    def _tick_playback(self) -> None:
        if not self._playing or self._current_anim is None:
            return
        anim = self._current_anim
        try:
            cur = int(float(self.frame_slider.get()))
        except Exception:
            cur = 0
        nxt = (cur + 1) % anim.frame_count
        # Set slider without triggering _on_frame_change's manual-scrub path.
        self.frame_slider.configure(command=lambda *_: None)
        self.frame_slider.set(nxt)
        self.frame_slider.configure(command=self._on_frame_change)
        self._show_frame(nxt)
        delay = max(20, anim.frame_delay_ms or 71)
        self._play_after_id = self.after(delay, self._tick_playback)

    def _draw_image(self, img: Image.Image) -> None:
        self.image_canvas.delete("all")
        # Fit into the canvas while preserving aspect.
        self.update_idletasks()
        cw = max(1, self.image_canvas.winfo_width())
        ch = max(1, self.image_canvas.winfo_height())
        iw, ih = img.size
        scale = min(cw / iw, ch / ih, 4.0)  # cap upscale at 4×
        if scale < 1.0:
            new_size = (max(1, int(iw * scale)), max(1, int(ih * scale)))
            img = img.resize(new_size, Image.Resampling.NEAREST)
        self._image_ref = ImageTk.PhotoImage(img)
        self.image_canvas.create_image(cw // 2, ch // 2, image=self._image_ref, anchor=tk.CENTER)

    def _preview_wave(self, data: bytes, desc: ResourceDescription) -> None:
        self._stop_playback()
        self._hide_text_preview()
        info = self._parse_wave_header(data)
        self.preview_info.set(f"{desc.name}  {info}")
        self.image_canvas.delete("all")
        self.frame_slider.configure(from_=0, to=0)
        self.frame_label.configure(text="audio")

    def _preview_text(self, data: bytes, desc: ResourceDescription) -> None:
        self._stop_playback()
        # Strip trailing NULs; games sometimes pad blob length.
        clean = data.rstrip(b"\x00")
        try:
            text = clean.decode("cp1252", errors="replace")
        except Exception:
            text = repr(clean[:2000])
        self.preview_info.set(f"{desc.name}  {_fmt_size(len(data))}  text")
        self.image_canvas.delete("all")
        self.frame_slider.configure(from_=0, to=0)
        self.frame_label.configure(text="text")
        self._show_text_preview(text)

    def _show_text_preview(self, text: str) -> None:
        self.image_canvas.pack_forget()
        self.text_preview.pack(fill=tk.BOTH, expand=True)
        self.text_preview.delete("1.0", tk.END)
        self.text_preview.insert(tk.END, text)

    def _hide_text_preview(self) -> None:
        if self.text_preview.winfo_ismapped():
            self.text_preview.pack_forget()
        if not self.image_canvas.winfo_ismapped():
            self.image_canvas.pack(fill=tk.BOTH, expand=True)

    def _parse_wave_header(self, data: bytes) -> str:
        if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            return f"size {_fmt_size(len(data))}, not a WAVE"
        import struct

        # Scan for fmt chunk
        i = 12
        fmt = None
        while i + 8 <= len(data):
            cid = data[i : i + 4]
            csz = struct.unpack_from("<I", data, i + 4)[0]
            if cid == b"fmt ":
                fmt = data[i + 8 : i + 8 + csz]
                break
            i += 8 + csz
        if not fmt or len(fmt) < 16:
            return "no fmt chunk"
        fmt_tag, ch, sr, _br, _ba, bps = struct.unpack_from("<HHIIHH", fmt, 0)
        return f"{ch}ch, {sr} Hz, {bps}-bit, {'PCM' if fmt_tag == 1 else f'tag {fmt_tag}'}  {_fmt_size(len(data))}"

    def _preview_binary(self, data: bytes, desc: ResourceDescription) -> None:
        self._stop_playback()
        self._hide_text_preview()
        head = data[:32]
        hexline = " ".join(f"{b:02x}" for b in head)
        asciiline = "".join(chr(b) if 32 <= b < 127 else "." for b in head)
        self.preview_info.set(
            f"{desc.name}  {_fmt_size(len(data))}\nhex : {hexline}\nchar: {asciiline}"
        )
        self.image_canvas.delete("all")

    # ---------------------------------------------------------- object tree dump

    def _dump_object_tree(self, handle: OrbHandle, obj_name: str) -> None:
        key = (handle.short, obj_name)
        root = self._loaded_object_cache.get(key)
        if root is None:
            from .viewer import load_root

            try:
                root, _ = load_root(handle.orb, obj_name, lenient=True)
            except Exception as e:
                self.dump_text.delete("1.0", tk.END)
                self.dump_text.insert(tk.END, f"(failed to deserialize: {e})")
                return
            self._loaded_object_cache[key] = root

        buf = io.StringIO()
        _render_tree(root, buf, max_depth=6)
        self.dump_text.delete("1.0", tk.END)
        self.dump_text.insert(tk.END, buf.getvalue())

    # --------------------------------------------------------------- actions

    def _save_current_resource(self) -> None:
        if self._current_resource_bytes is None:
            return
        default = self._current_resource_name or "resource.bin"
        out = filedialog.asksaveasfilename(initialfile=default)
        if out:
            Path(out).write_bytes(self._current_resource_bytes)
            self.status_var.set(f"Saved {out}")

    def _play_current_resource(self) -> None:
        if self._current_resource_bytes is None:
            return
        lname = self._current_resource_name.lower()
        if not lname.endswith((".wav", ".vox")):
            self.status_var.set("Play only works for WAV/VOX")
            return
        try:
            _play_wave(self._current_resource_bytes)
            self.status_var.set(f"Playing {self._current_resource_name}")
        except Exception as e:
            messagebox.showerror("Play failed", str(e))

    def _open_orb_dialog(self) -> None:
        path = filedialog.askopenfilename(
            filetypes=[("ORB containers", "*.ORB *.orb"), ("All files", "*.*")]
        )
        if not path:
            return
        try:
            orb = OrbFile(path)
            orb.open()
        except Exception as e:
            messagebox.showerror("Open failed", str(e))
            return
        # Ask for optional BRO if the name suggests Peril.
        bro = None
        if "pptp" in os.path.basename(path).lower() or "peril" in os.path.basename(path).lower():
            ask = filedialog.askopenfilename(
                title="Optional: pick a .BRO sidecar (cancel if none)",
                filetypes=[("BRO sidecar", "*.BRO *.bro"), ("All files", "*.*")],
            )
            if ask:
                bro = Path(ask)
        short = os.path.basename(path)
        self.handles.append(OrbHandle(path=Path(path), orb=orb, bro_path=bro, short=short))
        self._populate_objects()
        self.status_var.set(f"Opened {path}")


def _safe_desc(orb: OrbFile, name: str) -> Optional[ObjectDescription]:
    try:
        return orb.get_object(name)
    except KeyError:
        return None


def _render_tree(obj: Any, buf: io.StringIO, *, max_depth: int, indent: int = 0, visited: Optional[set[int]] = None) -> None:
    if visited is None:
        visited = set()
    pad = "  " * indent

    if obj is None:
        buf.write(f"{pad}null\n")
        return
    if isinstance(obj, (str, int, float, bool)):
        buf.write(f"{pad}{obj!r}\n")
        return
    if isinstance(obj, PinkObject):
        header = f"[{obj._pink_class}]"
        name_val = obj.__dict__.get("name")
        if name_val is not None:
            header += f" {name_val!r}"
        if id(obj) in visited:
            buf.write(f"{pad}{header} <ref>\n")
            return
        visited.add(id(obj))
        buf.write(f"{pad}{header}\n")
        if max_depth <= 0:
            buf.write(f"{pad}  ...\n")
            return
        for key, val in _ordered_attrs(obj):
            if key == "name":
                continue
            if isinstance(val, (str, int, float, bool)) or val is None:
                buf.write(f"{pad}  {key} = {val!r}\n")
            elif isinstance(val, list):
                if not val:
                    buf.write(f"{pad}  {key} = []\n")
                elif all(isinstance(x, (str, int, float, bool)) for x in val):
                    buf.write(f"{pad}  {key} = {val!r}\n")
                else:
                    buf.write(f"{pad}  {key} [{len(val)}]:\n")
                    for item in val:
                        _render_tree(
                            item, buf, max_depth=max_depth - 1, indent=indent + 2, visited=visited
                        )
            elif isinstance(val, dict):
                buf.write(f"{pad}  {key} = {val!r}\n")
            else:
                buf.write(f"{pad}  {key}:\n")
                _render_tree(
                    val, buf, max_depth=max_depth - 1, indent=indent + 2, visited=visited
                )
        return
    if isinstance(obj, list):
        buf.write(f"{pad}[{len(obj)}]:\n")
        for x in obj:
            _render_tree(x, buf, max_depth=max_depth - 1, indent=indent + 1, visited=visited)
        return
    buf.write(f"{pad}{obj!r}\n")


# ---------------------------------------------------------------------- entry


def run(argv: list[str] | None = None) -> int:
    base = Path.cwd()
    handles = _auto_discover(base)
    if not handles:
        # Try to be helpful if run from elsewhere — pop Open dialog.
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            "No ORB found",
            f"No HPP.ORB or PPTP.ORB found in {base}. Use File > Open after the window opens.",
        )
        root.destroy()
        app = PinkViewer([])
    else:
        app = PinkViewer(handles)
    app.mainloop()
    for h in handles:
        h.orb.close()
    return 0


if __name__ == "__main__":
    sys.exit(run())
