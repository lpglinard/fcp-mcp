"""fcp_inspect_library on synthetic Final Cut library databases."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
from pathlib import Path

import pytest

from fcp_mcp import server
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.fcp_control import library_inspection
from fcp_mcp.security.paths import PathPolicy
from fcp_mcp.utils import keyed_archive
from tests.fake_apps import EventDatabase, effect_md
from tests.fake_apps import keyed_archive as encode_archive

CLOUD_UID = "Cloud:3C001C44-127B-4BC7-A47F-4C3A088BA972"
BUILTIN_UID = ".../Effects.localized/Stylize.localized/Film Grain.localized/Film Grain.moef"
USER_UID = "~/Effects.localized/DesignStudio/Split Screen KYP5/Split Screen KYP5.moef"
DROPPED_UID = "FxPlug:D71CA750-93AD-4872-B6CA-9B9A40946D36"


def _project_database() -> EventDatabase:
    db = EventDatabase()
    project = db.add("FFAnchoredCollection", md={"displayName": "Probe", "isProject": True})
    db.add("FFAnchoredSequence", md={"displayName": "Probe"})
    db.add(
        "FFMediaEventProject",
        md={"displayName": "Probe", "effectReferences": [BUILTIN_UID, CLOUD_UID]},
    )
    p1 = db.clip("P1 cloud", effects=[effect_md("Metades Verticais", CLOUD_UID)])
    p2 = db.clip("P2 dropped")
    p4 = db.clip(
        "P4 builtin",
        effects=[
            effect_md("Film Grain", BUILTIN_UID),
            # An intrinsic type that ended up in the applied list is still intrinsic.
            {"type": "FFStabilizationEffect", "md": {"displayName": "Stabilization"}},
        ],
    )
    db.relate(project, "containedItems", p1, p2, p4, container="NSArray")
    # Media components carry only intrinsic effects and are omitted.
    db.clip("lab_clip - v1", kind="FFAnchoredMediaComponent")
    # A component with an applied effect is kept.
    db.clip("lab_clip - v2", kind="FFAnchoredMediaComponent",
            effects=[effect_md("Split Screen KYP5", USER_UID)])
    # An effect object no clip reaches.
    db.add("FFMotionEffect", md={"displayName": "Loose", "effectID": "FFGaussianBlur"})
    # Rows with unreadable or missing metadata are tolerated.
    db.add("FFAssetRef", raw_md=b"garbage")
    db.add("FFAssetRef", md=None)
    return db


@pytest.fixture
def library(tmp_path: Path) -> Path:
    bundle = tmp_path / "Movies" / "Nova Library.fcpbundle"
    event = EventDatabase()
    event.add("FFAnchoredSequence", md={"displayName": "Probe"})
    event.add("FFAnchoredClip", md={"displayName": "Browser Clip"})
    event.write(bundle / "UID Probe" / library_inspection.DATABASE_NAME)
    _project_database().write(bundle / "UID Probe" / "Probe" / library_inspection.DATABASE_NAME)
    other = EventDatabase()
    other.clip("Q1", effects=[effect_md("Split Screen KYP5", USER_UID)])
    other.write(bundle / "Other Event" / "Other Project" / library_inspection.DATABASE_NAME)
    other.write(bundle / "Other Event" / library_inspection.DATABASE_NAME)
    (bundle / "Not An Event").mkdir()
    # Final Cut's cache and temp folders hold database copies; they are not events.
    other.write(bundle / ".fcpcache" / "Cached" / library_inspection.DATABASE_NAME)
    other.write(bundle / "__Temp" / library_inspection.DATABASE_NAME)
    (bundle / "Linked Event").symlink_to(bundle / "Other Event")
    return bundle


@pytest.fixture
def policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path / "Movies"),
            "FCP_MCP_ALLOWED_ROOTS": str(tmp_path / "Movies"),
            "FCP_MCP_PROFILE": "full",
        },
        home=tmp_path,
    )
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config))


def _clips(project) -> dict[str, list[str | None]]:
    return {clip.name: [effect.effect_id for effect in clip.effects] for clip in project.clips}


def test_inspect_library_lists_applied_effects_per_clip(library):
    inspection = library_inspection.inspect_library(library)

    assert [event.name for event in inspection.events] == ["Other Event", "UID Probe"]
    probe_event = inspection.events[1]
    assert [clip.name for clip in probe_event.clips] == ["Browser Clip"]
    (project,) = probe_event.projects
    assert project.name == "Probe"
    assert _clips(project) == {
        "P1 cloud": [CLOUD_UID],
        "P2 dropped": [],
        "P4 builtin": [BUILTIN_UID],
        "lab_clip - v2": [USER_UID],
    }
    p4 = next(clip for clip in project.clips if clip.name == "P4 builtin")
    assert p4.intrinsic_effect_count == 3
    assert p4.effects[0].display_name == "Film Grain"
    assert p4.effects[0].effect_type == "effect.video.filter"
    assert project.effect_references == [BUILTIN_UID, CLOUD_UID]
    assert [effect.effect_id for effect in project.unattributed_effects] == ["FFGaussianBlur"]
    assert inspection.warnings == []


def test_filters_select_events_and_projects(library):
    only_other = library_inspection.inspect_library(library, event="other")
    assert [event.name for event in only_other.events] == ["Other Event"]
    by_project = library_inspection.inspect_library(library, project="PROBE")
    assert [event.name for event in by_project.events] == ["UID Probe"]
    assert by_project.events[0].clips == []
    assert library_inspection.inspect_library(library, project="nothing").events == []


def test_databases_are_never_modified(library):
    files = sorted(library.rglob("*"))
    digests = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files
               if path.is_file()}

    library_inspection.inspect_library(library)

    assert sorted(library.rglob("*")) == files
    assert all(hashlib.sha256(p.read_bytes()).hexdigest() == d for p, d in digests.items())


def test_unreadable_databases_become_warnings(library):
    broken = library / "Broken" / library_inspection.DATABASE_NAME
    broken.parent.mkdir()
    broken.write_bytes(b"not sqlite")
    empty = library / "Broken" / "Empty Project" / library_inspection.DATABASE_NAME
    empty.parent.mkdir()
    import sqlite3
    sqlite3.connect(empty).close()

    inspection = library_inspection.inspect_library(library, event="broken")

    assert len(inspection.warnings) == 2
    assert inspection.events[0].projects == []


def test_tool_reports_expected_effects(library, policy):
    outcome = server.fcp_inspect_library(
        str(library),
        expected_effect_uids=json.dumps([CLOUD_UID, USER_UID, DROPPED_UID, CLOUD_UID]),
    )

    result = outcome.structured
    expected = {record.uid: record for record in result.expected_effects}
    assert list(expected) == [CLOUD_UID, USER_UID, DROPPED_UID]
    assert expected[CLOUD_UID].found and expected[CLOUD_UID].referenced
    assert expected[CLOUD_UID].match == "clip"
    assert expected[CLOUD_UID].clips == ["UID Probe/Probe/P1 cloud"]
    assert sorted(expected[USER_UID].clips) == [
        "Other Event/Other Project/Q1",
        "Other Event/Q1",
        "UID Probe/Probe/lab_clip - v2",
    ]
    assert expected[DROPPED_UID].match is None
    assert result.missing_effect_uids == [DROPPED_UID]
    assert "P2 dropped: no effects" in outcome.text
    assert "Expected effects found: 2/3; missing: " + DROPPED_UID in outcome.text


TITLE_UID = "~/Titles.localized/DesignStudio/Typo Title AB12/Typo Title AB12.moti"
GENERATOR_UID = ".../Generators.localized/Solids.localized/Custom.localized/Custom.motn"
EVENT_ONLY_UID = "~/Transitions.localized/DesignStudio/Swipe CD34/Swipe CD34.motr"


@pytest.fixture
def title_library(tmp_path: Path) -> Path:
    """A project whose title and generator reach their effects outside an effect stack."""
    bundle = tmp_path / "Movies" / "Titles.fcpbundle"
    project = EventDatabase()
    project.add("FFMediaEventProject", md={"displayName": "Titles", "isProject": True,
                                           "effectReferences": [TITLE_UID, GENERATOR_UID]})
    title = project.add("FFAnchoredGenerator", md={"displayName": "Typo Title"})
    title_effect = project.add("FFMotionEffect", md={
        "displayName": "Typo Title", "effectID": TITLE_UID, "effectType": "effect.video.title",
    })
    project.relate(title, "effect", title_effect)
    generator = project.add("FFAnchoredGenerator", md={"displayName": "Custom"})
    generator_effect = project.add("FFMotionEffect", md={
        "displayName": "Custom", "effectID": GENERATOR_UID,
        "effectType": "effect.video.generator",
    })
    project.relate(generator, "effect", generator_effect)
    project.write(bundle / "Event" / "Titles" / library_inspection.DATABASE_NAME)
    event = EventDatabase()
    event.add("FFMediaEventProject", md={"displayName": "Event",
                                         "effectReferences": [EVENT_ONLY_UID]})
    event.add("FFMotionEffect", md={"displayName": "Loose", "effectID": "FFGaussianBlur"})
    event.write(bundle / "Event" / library_inspection.DATABASE_NAME)
    return bundle


def test_effects_outside_a_clip_stack_and_event_data_are_kept(title_library):
    inspection = library_inspection.inspect_library(title_library)

    (event,) = inspection.events
    assert [effect.effect_id for effect in event.unattributed_effects] == ["FFGaussianBlur"]
    assert event.effect_references == [EVENT_ONLY_UID]
    (project,) = event.projects
    assert [effect.effect_id for effect in project.unattributed_effects] == [
        TITLE_UID,
        GENERATOR_UID,
    ]
    assert all(clip.effects == () for clip in project.clips)


def test_tool_counts_titles_generators_and_event_references_as_found(title_library, policy):
    outcome = server.fcp_inspect_library(
        str(title_library),
        expected_effect_uids=json.dumps(
            [TITLE_UID, GENERATOR_UID, "FFGaussianBlur", EVENT_ONLY_UID, DROPPED_UID]
        ),
    )

    result = outcome.structured
    expected = {record.uid: record for record in result.expected_effects}
    assert expected[TITLE_UID].match == "unattributed"
    assert expected[TITLE_UID].scopes == ["Event/Titles"]
    assert expected[TITLE_UID].clips == [] and expected[TITLE_UID].referenced
    assert expected[GENERATOR_UID].found and expected[GENERATOR_UID].match == "unattributed"
    assert expected["FFGaussianBlur"].scopes == ["Event"]
    assert expected[EVENT_ONLY_UID].match == "referenced"
    assert expected[EVENT_ONLY_UID].found and expected[EVENT_ONLY_UID].scopes == []
    assert expected[DROPPED_UID].match is None and not expected[DROPPED_UID].found
    assert result.missing_effect_uids == [DROPPED_UID]
    assert result.events[0].effect_references == [EVENT_ONLY_UID]
    assert [e.effect_id for e in result.events[0].unattributed_effects] == ["FFGaussianBlur"]
    assert f"(not on a clip) Typo Title ({TITLE_UID})" in outcome.text
    assert f"{EVENT_ONLY_UID}: referenced" in outcome.text


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"expected_effect_uids": "{"}, ErrorCode.INVALID_ARGUMENTS),
        ({"expected_effect_uids": '["", 3]'}, ErrorCode.INVALID_ARGUMENTS),
        ({"expected_effect_uids": '{"a": 1}'}, ErrorCode.INVALID_ARGUMENTS),
        ({"event": "missing"}, ErrorCode.TARGET_NOT_FOUND),
    ],
)
def test_tool_rejects_bad_arguments(library, policy, arguments, code):
    with pytest.raises(FCPMCPError) as caught:
        server.fcp_inspect_library(str(library), **arguments)
    assert caught.value.code is code


def test_tool_enforces_path_policy(library, policy, tmp_path):
    outside = tmp_path / "Elsewhere.fcpbundle"
    outside.mkdir()
    with pytest.raises(FCPMCPError) as caught:
        server.fcp_inspect_library(str(outside))
    assert caught.value.code is ErrorCode.PATH_OUTSIDE_SCOPE
    not_bundle = tmp_path / "Movies" / "Folder"
    not_bundle.mkdir()
    with pytest.raises(FCPMCPError) as caught:
        server.fcp_inspect_library(str(not_bundle))
    assert caught.value.code is ErrorCode.INVALID_PATH


def test_keyed_archive_decoding():
    data = encode_archive({"displayName": "X", "list": [1, "a", None], "nested": {"k": 2.5}})
    assert keyed_archive.decode(data) == {
        "displayName": "X", "list": [1, "a", None], "nested": {"k": 2.5}
    }
    with pytest.raises(keyed_archive.KeyedArchiveError):
        keyed_archive.decode(b"nope")
    with pytest.raises(keyed_archive.KeyedArchiveError):
        keyed_archive.decode(plistlib.dumps([1, 2]))
    with pytest.raises(keyed_archive.KeyedArchiveError):
        keyed_archive.decode(plistlib.dumps({"$objects": []}))
    assert keyed_archive.decode_or_none(None) is None
    assert keyed_archive.decode_or_none(b"nope") is None


def test_keyed_archive_cycles_dates_and_data_are_bounded():
    uid = plistlib.UID
    archive = {
        "$archiver": "NSKeyedArchiver",
        "$version": 100000,
        "$top": {"root": uid(1)},
        "$objects": [
            "$null",
            {"NS.keys": [uid(2), uid(3), uid(4)], "NS.objects": [uid(1), uid(5), uid(6)],
             "$class": uid(7)},
            "self",
            "when",
            "blob",
            {"NS.time": 817732671.5, "$class": uid(7)},
            b"\x00\x01\x02",
            {"$classname": "NSDictionary"},
        ],
    }
    decoded = keyed_archive.decode(plistlib.dumps(archive, fmt=plistlib.FMT_BINARY))
    assert decoded == {"self": None, "when": 817732671.5, "blob": "<3 bytes>"}


# Opt-in check against a real probe library built by importing FCPXML into
# Final Cut Pro Creator Studio, e.g.
# FCP_MCP_PROBE_LIBRARY=~/Movies/Nova.fcpbundle with event/project "UID Probe 1"
# whose clips P1 (Cloud uid) and P4 (built-in template) kept their effects while
# P2/P3 (MotionVFX FxPlug uids) and P5 (native uid) lost them.
_PROBE_LIBRARY = os.environ.get("FCP_MCP_PROBE_LIBRARY", "")
_NOVA = Path(_PROBE_LIBRARY).expanduser() if _PROBE_LIBRARY else Path()
_PROBE = _NOVA / "UID Probe 1" / "UID Probe 1" / library_inspection.DATABASE_NAME


@pytest.mark.skipif(
    not _PROBE_LIBRARY or not _PROBE.is_file(),
    reason="Set FCP_MCP_PROBE_LIBRARY to a probe library to run this live check",
)
def test_live_nova_probe_library_keeps_the_expected_effects():
    inspection = library_inspection.inspect_library(_NOVA, event="UID Probe 1")
    (project,) = inspection.events[0].projects
    clips = {clip.name.split()[0]: clip for clip in project.clips}

    assert [effect.effect_id for effect in clips["P1"].effects] == [CLOUD_UID]
    assert [effect.effect_id for effect in clips["P4"].effects] == [BUILTIN_UID]
    for name in ("P2", "P3", "P5"):
        assert clips[name].effects == ()
    # Final Cut does not keep dropped uids in effectReferences either.
    assert DROPPED_UID not in project.effect_references
    assert set(project.effect_references) == {CLOUD_UID, BUILTIN_UID}
    second = library_inspection.inspect_library(_NOVA, event="fcp-mcp teste UID 2")
    if second.events and second.events[0].projects:
        q_clips = {clip.name.split()[0]: clip for clip in second.events[0].projects[0].clips}
        for name in ("Q1", "Q2", "Q4"):
            assert [effect.effect_id[:2] for effect in q_clips[name].effects] == ["~/"]
        assert q_clips["Q3"].effects == ()
