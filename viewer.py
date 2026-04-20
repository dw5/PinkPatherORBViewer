"""High-level loading entry points + tree pretty-printer."""
from __future__ import annotations

from typing import Any, Iterator

from .archive import Archive, PinkObject
from .classes import load_game_page, load_module, load_pink_game
from .orb import ObjectDescription, OrbFile


# Payload size for an ObjectDescription is unknown (the table doesn't store it),
# but ORB entries are always followed by their resource table or the next object,
# so reading to the next object's start is enough. Simpler: slurp "enough" bytes.
# Since individual payloads are small (rarely > a few MB for a GamePage), we can
# read up to the resource-table offset for that object.
def _payload_bytes(orb: OrbFile, obj: ObjectDescription) -> bytes:
    end = obj.resources_offset if obj.resources_offset else orb.table_offset
    size = end - obj.objects_offset
    if size <= 0:
        # Fallback: read 4 MB.
        size = 4 * 1024 * 1024
    return orb.read_object_blob(obj, size)


def load_root(orb: OrbFile, name: str, *, lenient: bool = False) -> tuple[PinkObject, Archive]:
    """Load a top-level object by its ObjectDescription name.

    Dispatches to the right ``load_*`` helper based on the entry. ``PinkGame``
    is the engine root (PinkEngine); everything else is treated as either a
    Module (and fall back to GamePage if that fails).
    """
    obj_desc = orb.get_object(name)
    payload = _payload_bytes(orb, obj_desc)
    ar = Archive(payload, source_name=f"{orb.path.name}:{name}", lenient=lenient)

    if name == "PinkGame":
        root = PinkObject("PinkEngine")
        load_pink_game(ar, root)
        return root, ar

    # Try Module first; if it blows up, rewind and try GamePage.
    root = PinkObject("Module")
    try:
        load_module(ar, root)
        return root, ar
    except Exception as module_err:
        ar2 = Archive(payload, source_name=f"{orb.path.name}:{name}", lenient=lenient)
        root = PinkObject("GamePage")
        try:
            load_game_page(ar2, root)
            return root, ar2
        except Exception as page_err:
            raise RuntimeError(
                f"failed to load {name!r} as Module ({module_err}) or GamePage ({page_err})"
            ) from page_err


# ----------------------------------------------------------------- pretty print


_ATTR_ORDER_HINTS = [
    "name", "actor", "action", "location", "next_module", "next_page",
    "file_name", "sound_name", "sfx_name", "vox", "value", "owner", "item",
    "recipient", "inventory_item",
    "x", "y", "z", "volume", "period", "range", "sample", "frame",
    "start_frame", "stop_frame", "style", "intro", "is_loop", "is_background",
    "centered", "scroll_bar", "text_rgb", "background_rgb",
    "hide_on_stop", "opaque", "command_type_raw", "command_type_pokus", "command_arg",
    "pda_link", "cursor", "to_calc_frame_positions",
]


def _ordered_attrs(obj: PinkObject) -> Iterator[tuple[str, Any]]:
    d = obj.__dict__
    seen: set[str] = set()
    for key in _ATTR_ORDER_HINTS:
        if key in d:
            seen.add(key)
            yield key, d[key]
    for key, val in d.items():
        if key in seen or key.startswith("_"):
            continue
        yield key, val


def _is_primitive(v: Any) -> bool:
    return isinstance(v, (str, int, float, bool)) or v is None


_DEFAULT_MAX_DEPTH = 8


def print_tree(
    obj: Any,
    *,
    depth: int = _DEFAULT_MAX_DEPTH,
    _indent: int = 0,
    _visited: set[int] | None = None,
) -> None:
    """Recursively print a deserialized PinkObject tree."""
    if _visited is None:
        _visited = set()

    pad = "  " * _indent

    if obj is None:
        print(f"{pad}null")
        return
    if isinstance(obj, PinkObject):
        oid = id(obj)
        header = f"[{obj._pink_class}]"
        if "name" in obj.__dict__:
            header += f" {obj.name!r}"
        if oid in _visited:
            print(f"{pad}{header} <ref>")
            return
        _visited.add(oid)

        print(f"{pad}{header}")
        if depth <= 0:
            print(f"{pad}  ...")
            return
        for key, val in _ordered_attrs(obj):
            if key == "name":
                continue  # already shown in the header
            if _is_primitive(val):
                print(f"{pad}  {key} = {val!r}")
            elif isinstance(val, list):
                if not val:
                    print(f"{pad}  {key} = []")
                elif all(_is_primitive(x) for x in val):
                    print(f"{pad}  {key} = {val!r}")
                else:
                    print(f"{pad}  {key} [{len(val)}]:")
                    for item in val:
                        print_tree(
                            item,
                            depth=depth - 1,
                            _indent=_indent + 2,
                            _visited=_visited,
                        )
            elif isinstance(val, dict):
                print(f"{pad}  {key} = {val!r}")
            else:
                print(f"{pad}  {key}:")
                print_tree(val, depth=depth - 1, _indent=_indent + 2, _visited=_visited)
        return
    if isinstance(obj, list):
        print(f"{pad}[{len(obj)}]:")
        for item in obj:
            print_tree(item, depth=depth - 1, _indent=_indent + 1, _visited=_visited)
        return
    print(f"{pad}{obj!r}")


# ------------------------------------------------------------- JSON-friendly


def to_plain(obj: Any, _visited: set[int] | None = None) -> Any:
    """Convert a PinkObject tree to plain dicts/lists for JSON export.
    Cycles become {"$ref": "<class>"} stubs."""
    if _visited is None:
        _visited = set()
    if obj is None or _is_primitive(obj):
        return obj
    if isinstance(obj, list):
        return [to_plain(x, _visited) for x in obj]
    if isinstance(obj, dict):
        return {k: to_plain(v, _visited) for k, v in obj.items()}
    if isinstance(obj, PinkObject):
        if id(obj) in _visited:
            return {"$ref": obj._pink_class, "name": obj.__dict__.get("name")}
        _visited.add(id(obj))
        out: dict[str, Any] = {"$class": obj._pink_class}
        for key, val in _ordered_attrs(obj):
            out[key] = to_plain(val, _visited)
        return out
    return repr(obj)
