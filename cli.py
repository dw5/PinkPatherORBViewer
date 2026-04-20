"""Command-line entry point for pinkview."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .orb import OrbFile
from .resources import extract_all
from .viewer import load_root, print_tree, to_plain


def cmd_info(args: argparse.Namespace) -> int:
    with OrbFile(args.orb) as orb:
        print(f"path        : {orb.path}")
        print(f"size        : {orb.path.stat().st_size:,} bytes")
        print(f"timestamp   : 0x{orb.timestamp:08x} ({orb.timestamp})")
        print(f"table offset: 0x{orb.table_offset:08x} ({orb.table_offset:,})")
        print(f"table size  : {orb.table_size} entries")
        print(f"major.minor : 2.0  (verified)")
    return 0


def cmd_objects(args: argparse.Namespace) -> int:
    pattern = re.compile(args.filter, re.IGNORECASE) if args.filter else None
    with OrbFile(args.orb) as orb:
        print(f"{'name':<20} {'obj_off':>10} {'res_off':>10} {'res_cnt':>8}")
        print("-" * 52)
        shown = 0
        for desc in orb.objects:
            if pattern and not pattern.search(desc.name):
                continue
            print(
                f"{desc.name:<20} {desc.objects_offset:>10,} {desc.resources_offset:>10,}"
                f" {desc.resources_count:>8,}"
            )
            shown += 1
        print(f"\n{shown} / {len(orb.objects)} shown")
    return 0


def cmd_resources(args: argparse.Namespace) -> int:
    with OrbFile(args.orb) as orb:
        obj = orb.get_object(args.obj_name)
        table = orb.read_resource_table(obj)
        print(f"object      : {obj.name}")
        print(f"res count   : {obj.resources_count}")
        print(f"res offset  : 0x{obj.resources_offset:08x}")
        print()
        print(f"{'name':<20} {'offset':>12} {'size':>10} bro")
        print("-" * 50)
        for r in table:
            print(f"{r.name:<20} {r.offset:>12,} {r.size:>10,} {'Y' if r.in_bro else '-'}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    with OrbFile(args.orb) as orb:
        root, ar = load_root(orb, args.obj_name, lenient=args.lenient)
    print_tree(root, depth=args.depth)
    if ar.unresolved:
        print(f"\n({len(ar.unresolved)} unresolved classes; rerun without --lenient to abort on first)")
        for u in ar.unresolved[:10]:
            print(f"  {u['class']} at pos 0x{u['pos']:x}")
    return 0


def cmd_json(args: argparse.Namespace) -> int:
    with OrbFile(args.orb) as orb:
        root, _ar = load_root(orb, args.obj_name, lenient=args.lenient)
    json.dump(to_plain(root), sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    out_path = Path(args.out)
    with OrbFile(args.orb) as orb:
        obj = orb.get_object(args.obj_name)
        table = orb.read_resource_table(obj)
        match = next((r for r in table if r.name.lower() == args.res_name.lower()), None)
        if match is None:
            print(f"no resource {args.res_name!r} in object {args.obj_name!r}", file=sys.stderr)
            return 1
        data = orb.read_resource(match)
        out_path.write_bytes(data)
        print(f"wrote {len(data):,} bytes to {out_path}")
    return 0


def _formats_from_args(args: argparse.Namespace) -> tuple[str, ...]:
    formats: list[str] = []
    if not args.no_gif:
        formats.append("gif")
    if not args.no_webp:
        formats.append("webp")
    if not args.no_mov:
        formats.append("mov")
    if args.webm:
        formats.append("webm")
    return tuple(formats)


def _summarize(counts: dict[str, int]) -> str:
    parts = []
    for key in ("raw", "png", "gif", "webp", "mov", "webm", "vox", "mus"):
        v = counts.get(key, 0)
        if v:
            parts.append(f"{v} {key}")
    if counts.get("skipped_bro"):
        parts.append(f"{counts['skipped_bro']} skipped (BRO missing)")
    if counts.get("cel_failed"):
        parts.append(f"{counts['cel_failed']} CEL decode failures")
    return ", ".join(parts) or "nothing"


def cmd_extract_all(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    bro = Path(args.bro) if args.bro else None
    formats = () if args.raw_only else _formats_from_args(args)
    with OrbFile(args.orb) as orb:
        counts = extract_all(
            orb,
            args.obj_name,
            out_dir,
            bro_path=bro,
            decode_cel=not args.raw_only,
            formats=formats,
            keep_raw_cel=args.keep_raw_cel,
        )
    print(f"{args.obj_name} -> {out_dir}: {_summarize(counts)}")
    return 0


def cmd_extract_everything(args: argparse.Namespace) -> int:
    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    bro = Path(args.bro) if args.bro else None
    formats = () if args.raw_only else _formats_from_args(args)
    total: dict[str, int] = {}
    t0 = __import__("time").time()
    with OrbFile(args.orb) as orb:
        locator = None
        from .resources import ResourceLocator

        locator = ResourceLocator(orb, bro_path=bro)
        try:
            resource_objs = [o for o in orb.objects if o.resources_count > 0]
            print(f"{len(resource_objs)} objects with resources in {args.orb}")
            for i, obj in enumerate(resource_objs):
                sub = out_root / obj.name
                try:
                    counts = extract_all(
                        orb,
                        obj.name,
                        sub,
                        decode_cel=not args.raw_only,
                        formats=formats,
                        keep_raw_cel=args.keep_raw_cel,
                        locator=locator,
                    )
                except Exception as e:
                    print(f"[{i+1}/{len(resource_objs)}] {obj.name}: ERROR {e}")
                    continue
                for k, v in counts.items():
                    total[k] = total.get(k, 0) + v
                elapsed = __import__("time").time() - t0
                print(
                    f"[{i+1}/{len(resource_objs)}] {obj.name}: {_summarize(counts)} "
                    f"({elapsed:.0f}s elapsed)"
                )
        finally:
            locator.close()
    print(f"\nTOTAL: {_summarize(total)}")
    return 0


def cmd_cel(args: argparse.Namespace) -> int:
    from . import cel as celmod
    from .resources import ResourceLocator, _export_cel

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    bro = Path(args.bro) if args.bro else None
    with OrbFile(args.orb) as orb:
        obj = orb.get_object(args.obj_name)
        table = orb.read_resource_table(obj)
        match = next((r for r in table if r.name.lower() == args.res_name.lower()), None)
        if match is None:
            print(f"no resource {args.res_name!r} in {args.obj_name!r}", file=sys.stderr)
            return 1
        locator = ResourceLocator(orb, bro_path=bro)
        try:
            data = locator.read(match)
        finally:
            locator.close()
    _export_cel(data, out_dir, match.name, formats=("gif", "webp", "webm"))
    anim = celmod.decode(data)
    print(
        f"{match.name}: {anim.width}x{anim.height}, {anim.frame_count} frames, "
        f"delay {anim.frame_delay_ms}ms, transparent index {anim.transparent_index}, "
        f"center ({anim.center_x}, {anim.center_y}) -> {out_dir}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pinkview", description="Pink Panther .ORB data viewer")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("info", help="show ORB header info")
    sp.add_argument("orb")
    sp.set_defaults(func=cmd_info)

    sp = sub.add_parser("objects", help="list object table entries")
    sp.add_argument("orb")
    sp.add_argument("--filter", help="case-insensitive regex filter on name")
    sp.set_defaults(func=cmd_objects)

    sp = sub.add_parser("resources", help="list resources inside one object")
    sp.add_argument("orb")
    sp.add_argument("obj_name")
    sp.set_defaults(func=cmd_resources)

    sp = sub.add_parser("show", help="deserialize an object and pretty-print the tree")
    sp.add_argument("orb")
    sp.add_argument("obj_name")
    sp.add_argument("--depth", type=int, default=8)
    sp.add_argument("--lenient", action="store_true", help="skip unknown classes instead of aborting")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("json", help="dump object tree as JSON")
    sp.add_argument("orb")
    sp.add_argument("obj_name")
    sp.add_argument("--lenient", action="store_true")
    sp.set_defaults(func=cmd_json)

    sp = sub.add_parser("extract", help="extract a single resource to a file")
    sp.add_argument("orb")
    sp.add_argument("obj_name")
    sp.add_argument("res_name")
    sp.add_argument("out")
    sp.set_defaults(func=cmd_extract)

    def _add_format_flags(p):
        p.add_argument("--bro", help="path to .BRO sidecar (for Peril resources)")
        p.add_argument("--raw-only", action="store_true", help="skip CEL decoding")
        p.add_argument("--no-gif", action="store_true", help="skip animated GIF output")
        p.add_argument("--no-webp", action="store_true", help="skip animated WebP output")
        p.add_argument(
            "--no-mov", action="store_true", help="skip ProRes 4444 MOV (alpha video)"
        )
        p.add_argument(
            "--webm",
            action="store_true",
            help="also write VP9 WebM (Chrome/Firefox only for alpha)",
        )
        p.add_argument(
            "--keep-raw-cel", action="store_true", help="also keep raw .CEL bytes alongside decoded formats"
        )

    sp = sub.add_parser("extract-all", help="extract every resource for one object")
    sp.add_argument("orb")
    sp.add_argument("obj_name")
    sp.add_argument("out_dir")
    _add_format_flags(sp)
    sp.set_defaults(func=cmd_extract_all)

    sp = sub.add_parser(
        "extract-everything",
        help="extract every resource of every object (one subdir per object)",
    )
    sp.add_argument("orb")
    sp.add_argument("out_dir")
    _add_format_flags(sp)
    sp.set_defaults(func=cmd_extract_everything)

    sp = sub.add_parser("cel", help="decode one CEL to PNG+GIF")
    sp.add_argument("orb")
    sp.add_argument("obj_name")
    sp.add_argument("res_name")
    sp.add_argument("out_dir")
    sp.add_argument("--bro")
    sp.set_defaults(func=cmd_cel)

    sp = sub.add_parser("gui", help="launch the Tkinter browser")
    sp.set_defaults(func=cmd_gui)

    sp = sub.add_parser(
        "webm-to-mov",
        help="transcode every .webm in a directory tree to ProRes 4444 .mov (keeps alpha)",
    )
    sp.add_argument("root", help="directory to walk recursively")
    sp.add_argument("--workers", type=int, default=4)
    sp.add_argument("--keep-webm", action="store_true", help="don't delete the .webm after converting")
    sp.set_defaults(func=cmd_webm_to_mov)

    return p


def cmd_webm_to_mov(args: argparse.Namespace) -> int:
    from .postprocess import webm_to_mov

    counts = webm_to_mov(
        Path(args.root), workers=args.workers, delete_original=not args.keep_webm
    )
    print(f"done: {counts['ok']} converted, {counts['fail']} failed")
    return 0 if counts["fail"] == 0 else 1


def cmd_gui(_args: argparse.Namespace) -> int:
    from .gui import run

    return run()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
