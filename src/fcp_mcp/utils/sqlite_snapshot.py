"""Read SQLite stores owned by other apps without touching the originals.

Final Cut Pro libraries and the MotionVFX extension keep Core Data SQLite
stores that their apps may be writing while we read. Opening them directly
could take locks, replay a write-ahead log into the original file, or leave
``-shm`` changes behind. Every read therefore goes through a private copy:
the database plus any ``-wal``/``-shm`` siblings are copied into a temporary
directory and the copy is opened read-only through a ``file:`` URI with
``mode=ro``.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

SIDECAR_SUFFIXES = ("-wal", "-shm")


def copy_database(database: Path, destination: Path) -> Path:
    """Copy ``database`` and its ``-wal``/``-shm`` siblings into ``destination``.

    Returns the path of the copied database. Missing sidecars are skipped.
    """
    target = destination / database.name
    shutil.copyfile(database, target)
    for suffix in SIDECAR_SUFFIXES:
        sidecar = database.with_name(database.name + suffix)
        if sidecar.is_file():
            shutil.copyfile(sidecar, destination / sidecar.name)
    return target


def open_read_only(database: Path) -> sqlite3.Connection:
    """Open ``database`` read-only through a ``file:`` URI (paths may contain spaces)."""
    uri = database.resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


@contextmanager
def read_only_snapshot(database: Path) -> Iterator[sqlite3.Connection]:
    """Yield a read-only connection to a private copy of ``database``.

    The copy (with its sidecars) lives in a temporary directory that is
    removed afterwards; the original files are only ever read.
    """
    with tempfile.TemporaryDirectory(prefix="fcp-mcp-sqlite-") as scratch:
        copy = copy_database(database, Path(scratch))
        with closing(open_read_only(copy)) as connection:
            yield connection
