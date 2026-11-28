"""Non-source fingerprints for finding complete source copies in wheel payloads.

Adler-32 only selects candidate windows; SHA-256 confirms every match. Normalizing
line endings and final newlines covers metadata serialization without treating
function names, shared signatures, or other snippets as complete source copies.
"""

from __future__ import annotations

import hashlib
import re
import zlib
from collections.abc import Iterable

SCHEME = "source-lf-v1"
MODULUS = 65521


def normalize_source(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").rstrip(b"\n")


def source_fingerprint(data: bytes) -> dict:
    normalized = normalize_source(data)
    return {
        "scheme": SCHEME,
        "length": len(normalized),
        "sha256": hashlib.sha256(normalized).hexdigest(),
        "adler32": zlib.adler32(normalized),
    }


def validate_fingerprint(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {"scheme", "length", "sha256", "adler32"}:
        raise ValueError("Missing source-copy fingerprint; rebuild with the current SEAL backend")
    if (
        value["scheme"] != SCHEME
        or type(value["length"]) is not int
        or value["length"] < 0
        or type(value["adler32"]) is not int
        or not 0 <= value["adler32"] < 2**32
        or not isinstance(value["sha256"], str)
        or re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is None
    ):
        raise ValueError("Invalid source-copy fingerprint")
    return value


def contains_source(data: bytes, fingerprints: Iterable[dict]) -> bool:
    """Find complete source text embedded in a larger non-native member.

    Empty source files have no implementation payload; their names are still audited.
    All other matches require the entire normalized source, never a short sample hash.
    """
    text = normalize_source(data)
    groups: dict[int, dict[int, set[str]]] = {}
    for fingerprint in fingerprints:
        fp = validate_fingerprint(fingerprint)
        size = fp["length"]
        if 0 < size <= len(text):
            groups.setdefault(size, {}).setdefault(fp["adler32"], set()).add(fp["sha256"])
    for size, checksums in groups.items():
        checksum = zlib.adler32(text[:size])
        a, b = checksum & 0xFFFF, checksum >> 16
        for start in range(len(text) - size + 1):
            if start:
                a = (a - text[start - 1] + text[start + size - 1]) % MODULUS
                b = (b - size * text[start - 1] + a - 1) % MODULUS
                checksum = b << 16 | a
            candidates = checksums.get(checksum)
            if candidates and hashlib.sha256(text[start : start + size]).hexdigest() in candidates:
                return True
    return False
