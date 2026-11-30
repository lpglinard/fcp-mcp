"""Read what a Final Cut Pro library actually contains (never modifies it).

A library bundle ``<Library>.fcpbundle`` holds one folder per event with a
Core Data SQLite store ``CurrentVersion.fcpevent``; each project of the event
lives in a sub-folder with its own ``CurrentVersion.fcpevent``. In those
stores:

* ``ZCOLLECTION`` rows are objects (``ZTYPE`` such as ``FFAnchoredCollection``
  or ``FFMotionEffect``) or named relationship containers (``ZTYPE`` ``NSSet``
  / ``NSArray`` with the relationship name in ``ZNAME``);
* the ``Z_<n>CHILDCOLLECTIONS`` link table connects a parent row
  (``Z_<n>PARENTCOLLECTIONS``) to a child row (``Z_<n>CHILDCOLLECTIONS``), so a
  clip reaches its effects as clip -> ``videoEffects`` -> ``FFEffectStack`` ->
  ``effects`` -> effect, and its built-in per-clip effects through
  ``intrinsicEffects``; ``persistedAnchoredObject`` points back to the owner
  and is never followed;
* ``ZCOLLECTIONMD.ZDICTIONARYDATA`` holds each object's metadata as an
  ``NSKeyedArchiver`` property list (``displayName``, ``effectID``,
  ``effectType``; the project's ``FFMediaEventProject`` row lists
  ``effectReferences``).

Effects that the clip walk above cannot attribute to a clip (for example a
title, transition or generator reaching its effect through a relationship
other than an effect stack) are kept as ``unattributed_effects`` of their
event or project store, together with the store's ``effectReferences``.

Every store is copied (with ``-journal``/``-wal``/``-shm`` siblings) to a
temporary folder, brought to its last committed state and opened read-only.
The purpose is to confirm that Final Cut kept the effects an FCPXML import
asked for: Final Cut drops unknown effect uids silently.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..utils import keyed_archive
from ..utils.sqlite_snapshot import read_only_snapshot

DATABASE_NAME = "CurrentVersion.fcpevent"
INTRINSIC_EFFECT_TYPES = frozenset(
    {
        "FFIntrinsicColorConformEffect",
        "FFHeColorEffect",
        "FFHeConformEffect",
        "FFRollingShutterEffect",
        "FFStabilizationEffect",
        "FFMotionBlurEffect",
    }
)
EFFECT_STACK_RELATIONS = ("videoEffects", "audioEffects", "effectStack")
APPLIED_RELATION = "effects"
INTRINSIC_RELATION = "intrinsicEffects"
_LINK_TABLE = re.compile(r"^Z_(\d+)CHILDCOLLECTIONS$")
_RELATIONSHIP_TYPES = ("NSSet", "NSArray", "NSOrderedSet")


class LibraryDatabaseError(ValueError):
    """A library store does not have the expected Core Data layout."""


@dataclass(frozen=True)
class EffectInfo:
    display_name: str | None
    effect_id: str | None
    effect_type: str | None
    object_type: str
    intrinsic: bool


@dataclass(frozen=True)
class ClipInfo:
    name: str
    object_type: str
    effects: tuple[EffectInfo, ...]
    intrinsic_effect_count: int


@dataclass
class StoreInspection:
    """One ``CurrentVersion.fcpevent`` store."""

    name: str | None
    clips: list[ClipInfo] = field(default_factory=list)
    unattributed_effects: list[EffectInfo] = field(default_factory=list)
    effect_references: list[str] = field(default_factory=list)


@dataclass
class ProjectInspection:
    name: str
    path: Path
    clips: list[ClipInfo] = field(default_factory=list)
    unattributed_effects: list[EffectInfo] = field(default_factory=list)
    effect_references: list[str] = field(default_factory=list)


@dataclass
class EventInspection:
    name: str
    path: Path
    clips: list[ClipInfo] = field(default_factory=list)
    unattributed_effects: list[EffectInfo] = field(default_factory=list)
    effect_references: list[str] = field(default_factory=list)
    projects: list[ProjectInspection] = field(default_factory=list)


@dataclass
class LibraryInspection:
    library: Path
    events: list[EventInspection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Row:
    pk: int
    name: str | None
    type: str | None

    @property
    def is_relationship(self) -> bool:
        return self.type in _RELATIONSHIP_TYPES


class _Graph:
    def __init__(
        self,
        rows: dict[int, _Row],
        links: dict[int, list[int]],
        metadata: dict[int, Any],
    ) -> None:
        self.rows = rows
        self.links = links
        self.metadata = metadata

    def related(self, pk: int, relation: str) -> list[int]:
        """Objects reached from ``pk`` through its relationship named ``relation``."""
        found: list[int] = []
        for container in self.links.get(pk, []):
            row = self.rows.get(container)
            if row is None or not row.is_relationship or row.name != relation:
                continue
            found.extend(child for child in self.links.get(container, []) if child in self.rows)
        return found

    def md(self, pk: int) -> dict[str, Any]:
        value = self.metadata.get(pk)
        return value if isinstance(value, dict) else {}


def _link_columns(connection: sqlite3.Connection) -> tuple[str, str, str]:
    tables = [
        str(name)
        for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    ]
    for table in tables:
        match = _LINK_TABLE.match(table)
        if match is None:
            continue
        columns = {str(row[1]) for row in connection.execute(f'PRAGMA table_info("{table}")')}
        parent = f"Z_{match.group(1)}PARENTCOLLECTIONS"
        child = f"Z_{match.group(1)}CHILDCOLLECTIONS"
        if parent in columns and child in columns:
            return table, parent, child
    raise LibraryDatabaseError("store has no Z_<n>CHILDCOLLECTIONS link table")


def _load_graph(connection: sqlite3.Connection) -> _Graph:
    try:
        rows = {
            int(pk): _Row(int(pk), name, kind)
            for pk, name, kind in connection.execute("SELECT Z_PK, ZNAME, ZTYPE FROM ZCOLLECTION")
        }
        metadata: dict[int, Any] = {}
        for owner, data in connection.execute(
            "SELECT ZCOLLECTION, ZDICTIONARYDATA FROM ZCOLLECTIONMD"
        ):
            if owner is not None:
                decoded = keyed_archive.decode_or_none(data)
                if decoded is not None:
                    metadata[int(owner)] = decoded
    except sqlite3.OperationalError as error:
        raise LibraryDatabaseError(f"store is not a Final Cut event database: {error}") from error
    table, parent, child = _link_columns(connection)
    links: dict[int, list[int]] = defaultdict(list)
    # Identifiers come from PRAGMA results validated against the pattern above.
    for source, target in connection.execute(
        f'SELECT "{parent}", "{child}" FROM "{table}" ORDER BY "{parent}", "{child}"'
    ):
        if source is not None and target is not None:
            links[int(source)].append(int(target))
    return _Graph(rows, links, metadata)


def _effect(graph: _Graph, pk: int, *, intrinsic_relation: bool) -> EffectInfo:
    md = graph.md(pk)
    kind = graph.rows[pk].type or ""

    def text(key: str) -> str | None:
        value = md.get(key)
        return value if isinstance(value, str) and value else None

    return EffectInfo(
        display_name=text("displayName"),
        effect_id=text("effectID"),
        effect_type=text("effectType"),
        object_type=kind,
        intrinsic=intrinsic_relation or kind in INTRINSIC_EFFECT_TYPES,
    )


def _clip_effects(graph: _Graph, pk: int) -> tuple[list[tuple[int, EffectInfo]], int]:
    applied: list[tuple[int, EffectInfo]] = []
    intrinsic = 0
    seen: set[int] = set()
    for relation in EFFECT_STACK_RELATIONS:
        for stack in graph.related(pk, relation):
            for effect_pk in graph.related(stack, APPLIED_RELATION):
                if effect_pk in seen:
                    continue
                seen.add(effect_pk)
                info = _effect(graph, effect_pk, intrinsic_relation=False)
                if info.intrinsic:
                    intrinsic += 1
                else:
                    applied.append((effect_pk, info))
            for effect_pk in graph.related(stack, INTRINSIC_RELATION):
                if effect_pk not in seen:
                    seen.add(effect_pk)
                    intrinsic += 1
    return applied, intrinsic


def _is_clip(graph: _Graph, row: _Row) -> bool:
    kind = row.type or ""
    if row.is_relationship or not kind.startswith("FFAnchored") or kind == "FFAnchoredSequence":
        return False
    md = graph.md(row.pk)
    return not md.get("isProject") and isinstance(md.get("displayName"), str)


def inspect_store(connection: sqlite3.Connection) -> StoreInspection:
    """Clips with their applied (non-intrinsic) effects, plus effect references."""
    graph = _load_graph(connection)
    inspection = StoreInspection(name=None)
    attributed: set[int] = set()
    for row in sorted(graph.rows.values(), key=lambda item: item.pk):
        md = graph.md(row.pk)
        if md.get("isProject") and isinstance(md.get("displayName"), str):
            inspection.name = inspection.name or md["displayName"]
        references = md.get("effectReferences")
        if isinstance(references, list):
            for reference in references:
                if isinstance(reference, str) and reference not in inspection.effect_references:
                    inspection.effect_references.append(reference)
        if not _is_clip(graph, row):
            continue
        applied, intrinsic = _clip_effects(graph, row.pk)
        attributed.update(pk for pk, _ in applied)
        # Media components (the audio/video parts inside a clip) are only noise
        # unless an effect was applied to them directly.
        if row.type == "FFAnchoredMediaComponent" and not applied:
            continue
        inspection.clips.append(
            ClipInfo(
                name=str(md["displayName"]),
                object_type=row.type or "",
                effects=tuple(info for _, info in applied),
                intrinsic_effect_count=intrinsic,
            )
        )
    if inspection.name is None:
        sequence = next(
            (
                graph.md(row.pk).get("displayName")
                for row in graph.rows.values()
                if row.type == "FFAnchoredSequence"
            ),
            None,
        )
        inspection.name = sequence if isinstance(sequence, str) else None
    for pk, row in sorted(graph.rows.items()):
        if pk in attributed or row.is_relationship:
            continue
        md = graph.md(pk)
        if "effectID" in md:
            info = _effect(graph, pk, intrinsic_relation=False)
            if not info.intrinsic:
                inspection.unattributed_effects.append(info)
    inspection.clips.sort(key=lambda clip: (clip.name.casefold(), clip.object_type))
    return inspection


def inspect_database(path: Path) -> StoreInspection:
    """Inspect one store through a private read-only copy."""
    with read_only_snapshot(path) as connection:
        return inspect_store(connection)


def _matches(name: str, wanted: str) -> bool:
    return not wanted or wanted.casefold() in name.casefold()


def _sorted_dirs(folder: Path) -> list[Path]:
    """Real sub-folders, skipping symlinks and Final Cut's hidden or internal folders.

    ``.fcpcache`` is a symlink to the library itself and ``__Temp`` holds
    scratch data; neither is an event or project.
    """
    try:
        return sorted(
            entry
            for entry in folder.iterdir()
            if entry.is_dir()
            and not entry.is_symlink()
            and not entry.name.startswith((".", "__"))
        )
    except OSError:
        return []


def inspect_library(
    library: Path,
    *,
    event: str = "",
    project: str = "",
) -> LibraryInspection:
    """Events and projects of ``library`` (case-insensitive substring filters)."""
    result = LibraryInspection(library=library)
    for event_dir in _sorted_dirs(library):
        event_db = event_dir / DATABASE_NAME
        project_dirs = [
            entry for entry in _sorted_dirs(event_dir) if (entry / DATABASE_NAME).is_file()
        ]
        if not (event_db.is_file() or project_dirs) or not _matches(event_dir.name, event):
            continue
        inspected_event = EventInspection(name=event_dir.name, path=event_dir)
        if not project and event_db.is_file():
            try:
                event_store = inspect_database(event_db)
            except (LibraryDatabaseError, sqlite3.Error, OSError) as error:
                result.warnings.append(f"{event_db}: {error}")
            else:
                inspected_event.clips = event_store.clips
                inspected_event.unattributed_effects = event_store.unattributed_effects
                inspected_event.effect_references = event_store.effect_references
        for project_dir in project_dirs:
            project_db = project_dir / DATABASE_NAME
            if not _matches(project_dir.name, project):
                continue
            try:
                store = inspect_database(project_db)
            except (LibraryDatabaseError, sqlite3.Error, OSError) as error:
                result.warnings.append(f"{project_db}: {error}")
                continue
            inspected_event.projects.append(
                ProjectInspection(
                    name=store.name or project_dir.name,
                    path=project_dir,
                    clips=store.clips,
                    unattributed_effects=store.unattributed_effects,
                    effect_references=store.effect_references,
                )
            )
        if project and not inspected_event.projects:
            continue
        result.events.append(inspected_event)
    return result

