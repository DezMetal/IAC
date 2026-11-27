"""zstore: compressed bytes say what they are and come back exactly."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from IAC import zstore  # noqa: E402


def test_round_trip_is_exact():
    text = "Ghost keeps what was said.\n" * 200 + "ünïcödé ✓"
    blob = zstore.pack(text)
    assert zstore.is_packed(blob)
    assert zstore.unpack(blob) == text
    assert len(blob) < len(text.encode("utf-8")) / 5


def test_plain_values_pass_through():
    assert zstore.unpack("plain") == "plain"
    assert zstore.unpack(b"plain bytes") == "plain bytes"
    assert zstore.unpack(None) is None
    assert not zstore.is_packed("DZ looks like magic but is text")


def test_unknown_format_is_refused_aloud():
    blob = bytearray(zstore.pack("x"))
    blob[2] = 99
    try:
        zstore.unpack(bytes(blob))
    except ValueError as e:
        assert "unknown format" in str(e)
    else:
        raise AssertionError("an unknown format must not be guessed")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
