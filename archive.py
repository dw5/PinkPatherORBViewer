"""MFC-style object serialization reader.

Ports engines/pink/archive.{h,cpp}.

Tag protocol (uint16 LE at each object position):
  0x0000              -> null
  0xFFFF              -> new class definition (schema, size, name, payload)
  tag & 0x8000 == 0   -> back-reference to already-deserialized object (skip deserialize)
  tag & 0x8000 != 0   -> class-id reference: new instance of same class as _obj_map[tag & ~0x8000]

Strings are Pascal-style: 1 byte length + bytes (no NUL). Decoded as cp1252.
"""
from __future__ import annotations

import io
import struct
from typing import Any, Callable, Optional

# Deserializer registry is populated by classes.py at import time.
DESERIALIZERS: dict[str, Callable[["Archive", Any], None]] = {}
# Constructor registry: class-name -> callable producing the Python object.
CONSTRUCTORS: dict[str, Callable[[str], Any]] = {}


class PinkObject:
    """Dynamic container for a deserialized game object.

    Uses a class name + arbitrary attributes so the tree printer can
    introspect without knowing concrete types. Cycles are common
    (Actor -> Page -> Actor); track visited ids when printing.
    """

    __slots__ = ("_pink_class", "__dict__")

    def __init__(self, pink_class: str):
        object.__setattr__(self, "_pink_class", pink_class)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<{self._pink_class} {sorted(self.__dict__)}>"


def _default_ctor(name: str) -> PinkObject:
    return PinkObject(name)


class UnknownClassError(Exception):
    def __init__(self, cls_name: str, pos: int):
        super().__init__(f"unknown class {cls_name!r} at offset 0x{pos:x}")
        self.cls_name = cls_name
        self.pos = pos


class Archive:
    def __init__(self, data: bytes | bytearray, *, source_name: str = "", lenient: bool = False):
        self._buf = memoryview(data)
        self._pos = 0
        self._size = len(data)
        # Dual maps paralleling the C++ implementation (archive.cpp:213-220).
        # Index 0 is the sentinel null object.
        self._obj_map: list[Any] = [None]
        self._cls_map: list[str] = ["_null"]
        self.source_name = source_name
        self.lenient = lenient
        # When lenient, record unresolved spots instead of raising.
        self.unresolved: list[dict] = []

    # ------------------------------------------------------------------ bytes

    @property
    def pos(self) -> int:
        return self._pos

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int) -> None:
        self._pos = pos

    def read_raw(self, n: int) -> bytes:
        if self._pos + n > self._size:
            raise EOFError(f"read past end at {self._pos} + {n} > {self._size}")
        out = bytes(self._buf[self._pos : self._pos + n])
        self._pos += n
        return out

    def skip(self, n: int) -> None:
        self._pos += n

    def read_byte(self) -> int:
        return self.read_raw(1)[0]

    def read_word(self) -> int:
        v = struct.unpack_from("<H", self._buf, self._pos)[0]
        self._pos += 2
        return v

    def read_dword(self) -> int:
        v = struct.unpack_from("<I", self._buf, self._pos)[0]
        self._pos += 4
        return v

    # ----------------------------------------------------------------- strings

    def read_string(self) -> str:
        n = self.read_byte()
        raw = self.read_raw(n)
        return raw.decode("cp1252", errors="replace")

    def skip_string(self) -> None:
        n = self.read_byte()
        self.skip(n)

    # ----------------------------------------------------------------- objects

    def map_object(self, obj: Any) -> None:
        """Register a pre-allocated object so later back-refs can reach it.

        Ports Archive::mapObject (archive.cpp:223-226).
        """
        self._obj_map.append(obj)
        self._cls_map.append(getattr(obj, "_pink_class", "_mapped"))

    def read_object(self) -> Any:
        """Read a tagged object. Mirrors Archive::readObject + parseObject."""
        obj, is_copy_returned = self._parse_object()
        if obj is not None and not is_copy_returned:
            self._deserialize(obj)
        return obj

    def _parse_object(self) -> tuple[Any, bool]:
        ob_tag = self.read_word()
        if ob_tag == 0x0000:
            return None, False

        if ob_tag == 0xFFFF:
            # New class definition.
            _schema = self.read_word()
            size = self.read_word()
            raw = self.read_raw(size)
            # MFC stores a 1-byte prefix before the class name (archive.cpp:254
            # strips it via `className+1`). First byte is a length-ish MFC prefix;
            # the real name follows.
            cls_name = raw[1:].decode("cp1252", errors="replace")

            ctor = CONSTRUCTORS.get(cls_name, _default_ctor)
            obj = ctor(cls_name)

            # Dual-append matches archive.cpp:259-263 ("basically a hack").
            self._obj_map.append(obj)
            self._cls_map.append(cls_name)
            self._obj_map.append(obj)
            self._cls_map.append(cls_name)
            return obj, False

        if ob_tag & 0x8000 == 0:
            # Back-reference: already-deserialized object; do NOT deserialize again.
            return self._obj_map[ob_tag], True

        # Class-copy: new instance of the class at index (tag & ~0x8000).
        idx = ob_tag & ~0x8000
        cls_name = self._cls_map[idx]
        ctor = CONSTRUCTORS.get(cls_name, _default_ctor)
        obj = ctor(cls_name)
        self._obj_map.append(obj)
        self._cls_map.append(cls_name)
        return obj, False

    def _deserialize(self, obj: Any) -> None:
        cls_name = getattr(obj, "_pink_class", None)
        if not cls_name:
            return
        fn = DESERIALIZERS.get(cls_name)
        if fn is None:
            if self.lenient:
                self.unresolved.append(
                    {"class": cls_name, "pos": self._pos, "source": self.source_name}
                )
                return
            raise UnknownClassError(cls_name, self._pos)
        fn(self, obj)

    # ------------------------------------------------------- utility readers

    def read_object_array(self) -> list[Any]:
        """Read an Array<T>: uint16 count, then count * readObject (utils.h:32-38)."""
        n = self.read_word()
        return [self.read_object() for _ in range(n)]

    def read_string_array(self) -> list[str]:
        """Read a StringArray: uint16 count, then count * readString (utils.h:42-49)."""
        n = self.read_word()
        return [self.read_string() for _ in range(n)]

    def read_string_map(self) -> dict[str, str]:
        """Read a StringMap: uint16 count, then count * (key, value) (utils.h:62-69)."""
        n = self.read_word()
        return {self.read_string(): self.read_string() for _ in range(n)}
