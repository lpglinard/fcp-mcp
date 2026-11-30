"""Read Apple ``.strings`` localization tables.

Bundles ship ``InfoPlist.strings`` either as a property list (binary or XML)
or as the old text format ``"key" = "value";`` in UTF-8 or UTF-16.
"""

from __future__ import annotations

import plistlib
import re
from pathlib import Path

MAX_STRINGS_BYTES = 4 * 1024 * 1024
_ENTRY = re.compile(r'"((?:[^"\\]|\\.)*)"\s*=\s*"((?:[^"\\]|\\.)*)"\s*;')
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda match: _ESCAPES.get(match.group(1), match.group(1)), text)


def _decode_text(data: bytes) -> str | None:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    else:
        encoding = "utf-8-sig"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        return None


def parse_strings(data: bytes) -> dict[str, str]:
    """Parse a ``.strings`` table; unreadable input yields an empty table."""
    try:
        loaded = plistlib.loads(data)
    except (plistlib.InvalidFileException, ValueError):
        loaded = None
    if isinstance(loaded, dict):
        return {str(key): value for key, value in loaded.items() if isinstance(value, str)}
    text = _decode_text(data)
    if text is None:
        return {}
    return {_unescape(key): _unescape(value) for key, value in _ENTRY.findall(text)}


def read_strings(path: Path) -> dict[str, str] | None:
    """Read a ``.strings`` file, or ``None`` when it is missing or too large."""
    try:
        if path.stat().st_size > MAX_STRINGS_BYTES:
            return None
        return parse_strings(path.read_bytes())
    except OSError:
        return None
