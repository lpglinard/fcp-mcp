"""Read SQLite stores owned by other apps without touching the originals.

Final Cut Pro libraries and the MotionVFX extension keep Core Data SQLite
stores that their apps may be writing while we read. Opening them directly
could take locks, replay a write-ahead log into the original file, or leave
``-shm`` changes behind. Every read therefore goes through a private copy:
the database plus any ``-journal``/``-wal``/``-shm`` siblings are copied into
a temporary directory. Final Cut library stores use a rollback journal and
the MotionVFX store uses a write-ahead log; when the app was in the middle of
a write, the copied main file holds uncommitted pages and the copied
``-journal`` (or ``-wal``) is what restores a consistent state. The private
copy is therefore opened read-write once so SQLite rolls back a hot journal or
recovers the WAL, then reopened read-only through a ``file:`` URI with
``mode=ro`` for the caller. A copy taken while a write is still in progress
can still be inconsistent if the journal itself was incomplete; such stores
surface as SQLite errors, which callers report as warnings.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")


def copy_database(database: Path, destination: Path) -> Path:
    """Copy ``database`` and its ``-journal``/``-wal``/``-shm`` siblings into ``destination``.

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


def recover_copy(database: Path) -> None:
    """Let SQLite roll back a hot journal or recover the WAL of a private copy.

    Only ever call this on a copy made by :func:`copy_database`: opening
    read-write is what allows SQLite to restore the last committed state
    (a ``mode=ro`` connection cannot roll back a hot journal).
    """
    uri = database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()


@contextmanager
def read_only_snapshot(database: Path) -> Iterator[sqlite3.Connection]:
    """Yield a read-only connection to a private copy of ``database``.

    The copy (with its sidecars) lives in a temporary directory that is
    removed afterwards; the original files are only ever read. The copy is
    first brought to its last committed state (see :func:`recover_copy`).
    """
    with tempfile.TemporaryDirectory(prefix="fcp-mcp-sqlite-") as scratch:
        copy = copy_database(database, Path(scratch))
        recover_copy(copy)
        with closing(open_read_only(copy)) as connection:
            yield connection
