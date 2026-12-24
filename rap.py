"""Read binarized ("rapified") Arma config files such as a binarized mission.sqm.

The result has the same shape as armaclass.parse() on the text version:
classes become dicts, arrays become lists, and numbers and strings stay as
they are, so the rest of the parser doesn't care which format it got.

File format: https://community.bistudio.com/wiki/raP_File_Format_-_Elite
"""

import struct
from typing import Any

SIGNATURE = b"\0raP"

# Entry types in a class body
_CLASS, _VALUE, _ARRAY, _EXTERN, _DELETE, _ARRAY_APPEND = range(6)
# Value types (class values and array elements)
_STRING, _FLOAT, _INT, _NESTED_ARRAY, _VARIABLE, _INT64 = 0, 1, 2, 3, 4, 6


def is_rapified(data: bytes) -> bool:
    return data[:4] == SIGNATURE


def _float32(raw: bytes, offset: int) -> float:
    """Shortest decimal that reads back as the same 32-bit float.

    Floats are stored as 32-bit, so 0.3 would come back as
    0.30000001192092896; this gives 0.3 again.
    """
    packed = raw[offset : offset + 4]
    value = struct.unpack("<f", packed)[0]
    if value != value or value in (float("inf"), float("-inf")):
        return value
    for digits in range(1, 10):
        candidate = float(f"{value:.{digits}g}")
        if struct.pack("<f", candidate) == packed:
            return candidate
    return value


class RapError(ValueError):
    pass


class _Reader:
    def __init__(self, data: bytes):
        self.data = data

    def string(self, pos: int) -> tuple[str, int]:
        end = self.data.find(b"\0", pos)
        if end == -1:
            raise RapError(f"Unterminated string at offset {pos}")
        return self.data[pos:end].decode("utf-8", errors="replace"), end + 1

    def compressed_int(self, pos: int) -> tuple[int, int]:
        value = shift = 0
        while True:
            byte = self.data[pos]
            pos += 1
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return value, pos
            shift += 7

    def scalar(self, kind: int, pos: int) -> tuple[Any, int]:
        if kind in (_STRING, _VARIABLE):
            return self.string(pos)
        if kind == _FLOAT:
            return _float32(self.data, pos), pos + 4
        if kind == _INT:
            return struct.unpack_from("<i", self.data, pos)[0], pos + 4
        if kind == _INT64:
            return struct.unpack_from("<q", self.data, pos)[0], pos + 8
        raise RapError(f"Unknown value type {kind} at offset {pos}")

    def array(self, pos: int) -> tuple[list, int]:
        count, pos = self.compressed_int(pos)
        items = []
        for _ in range(count):
            kind = self.data[pos]
            pos += 1
            if kind == _NESTED_ARRAY:
                item, pos = self.array(pos)
            else:
                item, pos = self.scalar(kind, pos)
            items.append(item)
        return items, pos

    def class_body(self, pos: int) -> dict:
        # Inherited class name: armaclass ignores it for text files, so do too.
        _parent, pos = self.string(pos)
        count, pos = self.compressed_int(pos)
        body: dict[str, Any] = {}
        for _ in range(count):
            kind = self.data[pos]
            pos += 1
            if kind == _CLASS:
                name, pos = self.string(pos)
                offset = struct.unpack_from("<I", self.data, pos)[0]
                pos += 4
                body[name] = self.class_body(offset)
            elif kind == _VALUE:
                value_kind = self.data[pos]
                name, pos = self.string(pos + 1)
                body[name], pos = self.scalar(value_kind, pos)
            elif kind == _ARRAY:
                name, pos = self.string(pos)
                body[name], pos = self.array(pos)
            elif kind == _ARRAY_APPEND:
                name, pos = self.string(pos + 4)  # skip the append flag
                body[name], pos = self.array(pos)
            elif kind in (_EXTERN, _DELETE):
                _name, pos = self.string(pos)
            else:
                raise RapError(f"Unknown entry type {kind} at offset {pos - 1}")
        return body


def derapify(data: bytes) -> dict:
    """Parse a rapified file into nested dicts and lists."""
    if not is_rapified(data):
        raise RapError("Not a rapified file")
    try:
        # Header: signature, two reserved ints, enum table offset; the root
        # class body starts right after it.
        return _Reader(data).class_body(16)
    except (IndexError, struct.error) as error:
        raise RapError("Truncated or corrupt rapified file") from error
