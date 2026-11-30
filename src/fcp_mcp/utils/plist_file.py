"""Read property lists from app bundles and preference files.

Bundle ``Info.plist`` files and preference plists are read best-effort: a
missing, unreadable or malformed file, or one whose top level is not a
dictionary, yields ``None`` instead of an exception.
"""

from __future__ import annotations

import plistlib
from pathlib import Path


def read_plist_dict(path: Path) -> dict[str, object] | None:
    """The dictionary stored in the property list at ``path``, or ``None``."""
    try:
        with path.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return data if isinstance(data, dict) else None


def non_empty_str(value: object) -> str | None:
    """``value`` when it is a non-empty string, else ``None``."""
    return value if isinstance(value, str) and value else None
