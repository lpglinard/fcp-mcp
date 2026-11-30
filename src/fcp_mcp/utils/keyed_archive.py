"""Decode ``NSKeyedArchiver`` binary property lists into plain Python values.

Final Cut Pro stores per-object metadata as keyed archives. Only the shapes
needed for inspection are decoded: dictionaries (``NS.keys``/``NS.objects``),
arrays and sets (``NS.objects``), strings (``NS.string``), dates (``NS.time``)
and plain objects (their fields, without ``$class``). Data blobs become a
short ``<N bytes>`` marker. Depth is bounded and reference cycles resolve to
``None`` so a malformed archive cannot recurse without limit.
"""

from __future__ import annotations

import plistlib
from typing import Any

MAX_DEPTH = 12


class KeyedArchiveError(ValueError):
    """The bytes are not a readable NSKeyedArchiver property list."""


def decode(data: bytes, *, max_depth: int = MAX_DEPTH) -> Any:
    """Return the archive's root object as dicts, lists and scalars."""
    try:
        archive = plistlib.loads(data)
    except (plistlib.InvalidFileException, ValueError, TypeError) as error:
        raise KeyedArchiveError(f"not a property list: {error}") from error
    if not isinstance(archive, dict):
        raise KeyedArchiveError("property list is not a keyed archive")
    objects = archive.get("$objects")
    top = archive.get("$top")
    if not isinstance(objects, list) or not isinstance(top, dict) or "root" not in top:
        raise KeyedArchiveError("keyed archive has no $objects/$top root")

    def resolve(value: Any, depth: int, active: frozenset[int]) -> Any:
        if isinstance(value, plistlib.UID):
            index = value.data
            if index in active or not 0 <= index < len(objects):
                return None
            active = active | {index}
            value = objects[index]
        if depth > max_depth:
            return None
        if value == "$null":
            return None
        if isinstance(value, bytes):
            return f"<{len(value)} bytes>"
        if isinstance(value, list):
            return [resolve(item, depth + 1, active) for item in value]
        if not isinstance(value, dict):
            return value
        if "NS.keys" in value and "NS.objects" in value:
            return {
                str(resolve(key, depth + 1, active)): resolve(item, depth + 1, active)
                for key, item in zip(value["NS.keys"], value["NS.objects"])
            }
        if "NS.objects" in value:
            return [resolve(item, depth + 1, active) for item in value["NS.objects"]]
        if "NS.string" in value:
            return resolve(value["NS.string"], depth + 1, active)
        if "NS.time" in value and len(value) <= 2:
            return value["NS.time"]
        return {
            key: resolve(item, depth + 1, active)
            for key, item in value.items()
            if key != "$class"
        }

    return resolve(top["root"], 0, frozenset())


def decode_or_none(data: object) -> Any:
    """Decode ``data`` when it is a readable archive, else return ``None``."""
    if not isinstance(data, bytes) or not data:
        return None
    try:
        return decode(data)
    except KeyedArchiveError:
        return None
