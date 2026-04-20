"""ORB / BRO container readers.

Ports engines/pink/file.{h,cpp} from ScummVM.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

ORB_MAGIC = b"ORB\0"
BRO_MAGIC = b"BRO\0"
ORB_MAJOR, ORB_MINOR = 2, 0
BRO_MAJOR, BRO_MINOR = 1, 0

OBJ_DESC_STRIDE = 32
RES_DESC_STRIDE = 26


def _decode_name(buf: bytes) -> str:
    end = buf.find(b"\0")
    if end >= 0:
        buf = buf[:end]
    return buf.decode("cp1252", errors="replace")


@dataclass
class ObjectDescription:
    name: str
    objects_offset: int
    objects_count: int  # unused by engine, kept for completeness
    resources_offset: int
    resources_count: int

    @classmethod
    def unpack(cls, data: bytes, offset: int = 0) -> "ObjectDescription":
        name = _decode_name(data[offset : offset + 16])
        objects_offset, objects_count, resources_offset, resources_count = struct.unpack_from(
            "<IIII", data, offset + 16
        )
        return cls(name, objects_offset, objects_count, resources_offset, resources_count)


@dataclass
class ResourceDescription:
    name: str
    offset: int
    size: int
    in_bro: bool

    @classmethod
    def unpack(cls, data: bytes, offset: int = 0) -> "ResourceDescription":
        name = _decode_name(data[offset : offset + 16])
        res_offset, size, in_bro = struct.unpack_from("<IIH", data, offset + 16)
        return cls(name, res_offset, size, bool(in_bro))


class OrbFile:
    """Seekable reader for a .ORB container.

    Keeps the file handle open across calls; use as a context manager:
        with OrbFile("HPP.ORB") as orb:
            ...
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._fh: BinaryIO | None = None
        self.timestamp: int = 0
        self.table_offset: int = 0
        self.table_size: int = 0
        self.objects: list[ObjectDescription] = []
        self._obj_by_name: dict[str, ObjectDescription] = {}

    def __enter__(self) -> "OrbFile":
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def open(self) -> None:
        self._fh = self.path.open("rb")
        magic = self._fh.read(4)
        if magic != ORB_MAGIC:
            raise ValueError(f"not an ORB file (magic {magic!r})")
        minor, major, self.timestamp, self.table_offset, self.table_size = struct.unpack(
            "<HHIII", self._fh.read(16)
        )
        if (major, minor) != (ORB_MAJOR, ORB_MINOR):
            raise ValueError(f"unsupported ORB version {major}.{minor}")
        if self.timestamp == 0:
            raise ValueError("zero timestamp — engine rejects this")

        self._fh.seek(self.table_offset)
        raw = self._fh.read(OBJ_DESC_STRIDE * self.table_size)
        self.objects = [
            ObjectDescription.unpack(raw, i * OBJ_DESC_STRIDE) for i in range(self.table_size)
        ]
        # case-insensitive lookup (mirrors scumm_stricmp bsearch)
        self._obj_by_name = {o.name.lower(): o for o in self.objects}

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    # ------------------------------------------------------------------

    def get_object(self, name: str) -> ObjectDescription:
        try:
            return self._obj_by_name[name.lower()]
        except KeyError:
            raise KeyError(f"no object named {name!r} in {self.path.name}") from None

    def read_resource_table(self, obj: ObjectDescription) -> list[ResourceDescription]:
        if obj.resources_count == 0:
            return []
        assert self._fh is not None
        self._fh.seek(obj.resources_offset)
        raw = self._fh.read(RES_DESC_STRIDE * obj.resources_count)
        return [
            ResourceDescription.unpack(raw, i * RES_DESC_STRIDE)
            for i in range(obj.resources_count)
        ]

    def read_resource(self, res: ResourceDescription) -> bytes:
        if res.in_bro:
            raise RuntimeError(
                f"resource {res.name!r} lives in the .BRO sidecar, not handled in v1"
            )
        assert self._fh is not None
        self._fh.seek(res.offset)
        return self._fh.read(res.size)

    def read_object_blob(self, obj: ObjectDescription, size: int) -> bytes:
        """Raw bytes at the object's serialized payload, for the Archive reader."""
        assert self._fh is not None
        self._fh.seek(obj.objects_offset)
        return self._fh.read(size)

    def stream(self) -> BinaryIO:
        assert self._fh is not None
        return self._fh


class BroFile:
    """Header-only reader for .BRO sidecar files.

    Engine code only validates the header and then treats the rest as a
    flat byte array indexed by ResourceDescription.offset.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._fh: BinaryIO | None = None
        self.timestamp: int = 0

    def open(self) -> None:
        self._fh = self.path.open("rb")
        magic = self._fh.read(4)
        if magic != BRO_MAGIC:
            raise ValueError(f"not a BRO file (magic {magic!r})")
        minor, major, self.timestamp = struct.unpack("<HHI", self._fh.read(8))
        if (major, minor) != (BRO_MAJOR, BRO_MINOR):
            raise ValueError(f"unsupported BRO version {major}.{minor}")

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def read(self, offset: int, size: int) -> bytes:
        assert self._fh is not None
        self._fh.seek(offset)
        return self._fh.read(size)
