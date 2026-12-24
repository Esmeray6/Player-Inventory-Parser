import struct

import pytest

import rap


def cstr(text: str) -> bytes:
    return text.encode() + b"\0"


def build(entries: bytes, count: int) -> bytes:
    """A rapified file whose root class body holds the given entries."""
    header = rap.SIGNATURE + struct.pack("<III", 0, 8, 0)
    return header + cstr("") + bytes([count]) + entries


def test_value_and_array_types():
    entries = (
        b"\x01\x00" + cstr("text") + cstr('say ""hi""')
        + b"\x01\x01" + cstr("float") + struct.pack("<f", 0.3)
        + b"\x01\x02" + cstr("int") + struct.pack("<i", -7)
        + b"\x01\x06" + cstr("int64") + struct.pack("<q", 2**40)
        + b"\x02" + cstr("nested") + b"\x02"
        + b"\x02" + struct.pack("<i", 1)
        + b"\x03\x02" + b"\x00" + cstr("a") + b"\x01" + struct.pack("<f", 1.5)
        + b"\x05" + struct.pack("<I", 1) + cstr("appended") + b"\x01\x00" + cstr("x")
        + b"\x03" + cstr("ExternClass")
        + b"\x04" + cstr("DeletedClass")
    )
    assert rap.derapify(build(entries, 8)) == {
        "text": 'say ""hi""',
        "float": 0.3,  # stored as 0.30000001192092896
        "int": -7,
        "int64": 2**40,
        "nested": [1, ["a", 1.5]],
        "appended": ["x"],
    }


def test_classes_are_read_by_offset():
    # Root body: one class entry pointing at a body stored further on.
    header_len = 16
    root = cstr("") + b"\x01" + b"\x00" + cstr("Child")
    child_offset = header_len + len(root) + 4
    child = cstr("Parent") + b"\x01" + b"\x01\x02" + cstr("x") + struct.pack("<i", 5)
    data = rap.SIGNATURE + struct.pack("<III", 0, 8, 0) + root + struct.pack("<I", child_offset) + child
    assert rap.derapify(data) == {"Child": {"x": 5}}


def test_long_class_counts_use_compressed_ints():
    entries = b"".join(b"\x01\x02" + cstr(f"v{i}") + struct.pack("<i", i) for i in range(200))
    header = rap.SIGNATURE + struct.pack("<III", 0, 8, 0)
    data = header + cstr("") + bytes([200 & 0x7F | 0x80, 200 >> 7]) + entries
    result = rap.derapify(data)
    assert len(result) == 200 and result["v199"] == 199


@pytest.mark.parametrize("data", [b"\0raP", b"\0raP" + b"\0" * 12 + b"\0\x05"])
def test_truncated_file(data):
    with pytest.raises(rap.RapError):
        rap.derapify(data)


def test_text_file_is_not_rapified():
    assert not rap.is_rapified(b"version=54;")
    with pytest.raises(rap.RapError):
        rap.derapify(b"version=54;")
