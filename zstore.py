"""
zstore -- the one way the D-Net ecosystem compresses what it keeps.

Second-brain data grows without bound: a Ghost's history, ledgers, run
records, exports. zstandard shrinks kept text to a fraction (measured
2026-11-24 on real lab data: Ghost memories to 41% with a trained dictionary,
the Aether ledger to 8%; DNetLab/GHOST_STANDARD.md 9).

THE RULE (operator, 2026-11-27): compress only what is never searched as
stored text. Semantic search, embeddings and SQL text matching all need the
words; compressed bytes answer none of them. So a Ghost's index and record
stay plain; its history and tombstones, archives, ledgers and exports may be
packed.

    from IAC import zstore
    blob = zstore.pack("text")          # bytes, self-describing
    zstore.unpack(blob)                 # -> "text"
    zstore.is_packed(blob)

A packed value starts with MAGIC and a format byte, so a reader never has
to guess whether bytes are compressed, and a format change stays readable.
`zstandard` is imported on first use; a host without it can still read
plain text and is told plainly what is missing when it meets packed bytes.
"""
from __future__ import annotations

MAGIC = b"DZ"
#: 1 = zstandard frame, no dictionary.
FORMAT_ZSTD = 1
LEVEL = 3

_c = _d = None


def _codec():
    global _c, _d
    if _c is None:
        try:
            import zstandard
        except ImportError as e:  # said, never a silent plain fallback
            raise RuntimeError("zstore needs the zstandard package (pip install zstandard): %s" % e)
        _c, _d = zstandard.ZstdCompressor(level=LEVEL), zstandard.ZstdDecompressor()
    return _c, _d


def is_packed(value) -> bool:
    return isinstance(value, (bytes, bytearray, memoryview)) and bytes(value[:2]) == MAGIC


def pack(text) -> bytes:
    """Text (or bytes) -> self-describing compressed bytes."""
    raw = text.encode("utf-8") if isinstance(text, str) else bytes(text or b"")
    c, _ = _codec()
    return MAGIC + bytes([FORMAT_ZSTD]) + c.compress(raw)


def unpack(value, as_text=True):
    """Packed bytes -> the original text (or bytes). Plain input is returned
    as it is, so a reader can take either."""
    if value is None:
        return None
    if not is_packed(value):
        if isinstance(value, (bytes, bytearray, memoryview)) and as_text:
            return bytes(value).decode("utf-8")
        return value
    data = bytes(value)
    fmt = data[2]
    if fmt != FORMAT_ZSTD:
        raise ValueError("zstore: unknown format %d (written by a newer version?)" % fmt)
    _, d = _codec()
    raw = d.decompress(data[3:])
    return raw.decode("utf-8") if as_text else raw


def ratio(text) -> float:
    """Packed size over plain size, for reports."""
    raw = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    return len(pack(raw)) / max(1, len(raw))
