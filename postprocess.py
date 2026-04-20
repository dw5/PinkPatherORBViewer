"""One-shot utilities for fixing up already-extracted asset trees.

``webm_to_mov`` walks a directory, transcodes every ``*.webm`` to a ProRes
4444 ``*.mov`` next to it, and deletes the WebM. Used to repair batches
produced before the MOV format was the default (VP9 alpha in WebM only
renders in Chrome/Firefox, while ProRes 4444 MOV renders everywhere).
"""
from __future__ import annotations

import concurrent.futures as cf
import time
from pathlib import Path
from typing import Iterator

from . import encode


def iter_webms(root: Path) -> Iterator[Path]:
    yield from root.rglob("*.webm")


def webm_to_mov(root: Path, *, workers: int = 4, delete_original: bool = True) -> dict[str, int]:
    if not encode.have_ffmpeg():
        raise RuntimeError("ffmpeg not on PATH")

    todo = list(iter_webms(root))
    if not todo:
        print(f"no webm files under {root}")
        return {"ok": 0, "fail": 0}

    print(f"converting {len(todo)} webm files in {root} ({workers} workers)")
    t0 = time.time()
    ok = fail = 0

    def _one(p: Path) -> tuple[Path, bool, str]:
        mov = p.with_suffix(".mov")
        try:
            encode.transcode_webm_to_mov(p, mov)
            if delete_original:
                p.unlink()
            return p, True, ""
        except Exception as e:
            return p, False, str(e)

    # ProRes encoding is single-threaded per job; use a small thread pool so
    # several ffmpegs run in parallel.
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (p, success, err) in enumerate(ex.map(_one, todo)):
            if success:
                ok += 1
            else:
                fail += 1
                print(f"  [{i+1}/{len(todo)}] FAIL {p.relative_to(root)}: {err}")
            if (i + 1) % 100 == 0 or (i + 1) == len(todo):
                elapsed = time.time() - t0
                rate = (i + 1) / max(1e-6, elapsed)
                remaining = (len(todo) - (i + 1)) / max(1e-6, rate)
                print(
                    f"  [{i+1}/{len(todo)}] {rate:.1f}/s, "
                    f"~{remaining/60:.1f} min remaining"
                )

    return {"ok": ok, "fail": fail}
