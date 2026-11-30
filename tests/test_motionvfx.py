"""MotionVFX library discovery (fcp_list_motionvfx) on synthetic bundles and stores."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from fcp_mcp import server
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.motion import library, motionvfx
from fcp_mcp.utils import apps
from fcp_mcp.utils import paths as utility_paths
from fcp_mcp.utils.apps import find_final_cut_pro
from fcp_mcp.utils.sqlite_snapshot import copy_database, read_only_snapshot
from tests.fake_apps import (
    APPLE_FILTER_UUID,
    FILM_LOOK_OSC_UUID,
    FILM_LOOK_UUID,
    OSC_UUID,
    make_final_cut,
    make_store,
    make_template,
)

COLLECTIONS = [
    {"collection_id": 98772, "downloaded_date": 1795775628.75, "collection_slug": "first-cut"},
]
QUEUE = [
    {"folder": "DesignStudio", "kind": "effects", "token": "KYP5", "name": "Split Screen",
     "version": "1.4", "src": "/x", "size": 1},
    {"folder": "DesignStudio", "kind": "titles", "token": "BR8G", "name": "Lower3rd",
     "version": "1.3", "src": "/y", "size": 2},
]


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    app = make_final_cut(tmp_path / "Applications")
    templates = tmp_path / "Movies" / "Motion Templates.localized"
    make_template(
        templates,
        "Effects.localized/DesignStudio/Split Screen KYP5/Split Screen KYP5.moef",
        plugin_uuids=(OSC_UUID, APPLE_FILTER_UUID),
    )
    make_template(
        templates,
        "Titles.localized/motionVFX Freebies/Jump 4KMN/Jump 4KMN.moti",
    )
    make_template(
        templates,
        "Effects.localized/Other Pack/Film Look/Film Look.moef",
        plugin_uuids=(FILM_LOOK_OSC_UUID,),
    )
    make_template(templates, "Effects.localized/Other Pack/Plain Glow/Plain Glow.moef",
                  plugin_uuids=(APPLE_FILTER_UUID,))
    store = tmp_path / "Group Containers" / "Model.sqlite"
    make_store(store, collections=COLLECTIONS, queue=QUEUE, favorites=["KYP5"],
               recents=["BR8G", "KYP5"])
    monkeypatch.setattr(utility_paths, "motion_templates_dir", lambda: templates)
    monkeypatch.setattr(motionvfx, "store_path", lambda home=None: store)
    monkeypatch.setattr(apps, "find_final_cut_pro", lambda **_: app)
    return {"app": app.path, "templates": templates, "store": store, "tmp": tmp_path}


def test_bundled_plugins_resolve_names_and_fold_on_screen_controls(setup):
    plugins = motionvfx.bundled_plugins(apps.find_final_cut_pro())
    by_name = {plugin.name: plugin for plugin in plugins}

    assert set(by_name) == {"mFilmLook", "mOSC 2"}
    assert by_name["mFilmLook"].uuid == FILM_LOOK_UUID
    assert by_name["mFilmLook"].companion_uuids == (FILM_LOOK_OSC_UUID,)
    assert by_name["mFilmLook"].group == "MotionVFX"
    assert by_name["mFilmLook"].kind == "filter"
    assert by_name["mOSC 2"].kind == "generator"
    assert by_name["mOSC 2"].group == "Utilities"
    assert APPLE_FILTER_UUID not in {plugin.uuid for plugin in plugins}


def test_load_library_merges_templates_store_and_plugins(setup):
    loaded = motionvfx.load_library(apps.find_final_cut_pro())
    items = {(item.name, item.token): item for item in loaded.items}

    assert set(items) == {
        ("Split Screen", "KYP5"),
        ("Jump", "4KMN"),
        ("Film Look", None),
        ("Lower3rd", "BR8G"),
    }
    split = items[("Split Screen", "KYP5")]
    assert split.installed and split.queued and split.favorite
    assert split.uid == "~/Effects.localized/DesignStudio/Split Screen KYP5/Split Screen KYP5.moef"
    assert [plugin.name for plugin in split.plugins] == ["mOSC 2"]
    assert split.store_version == "1.4"
    # Found through its embedded plug-in (on-screen-control companion), not its folder.
    film = items[("Film Look", None)]
    assert film.installed and [p.name for p in film.plugins] == ["mFilmLook"]
    queued = items[("Lower3rd", "BR8G")]
    assert queued.installed is False and queued.uid is None and queued.path is None
    assert queued.category == "Titles"
    assert ("Plain Glow", None) not in items
    assert loaded.collections[0].slug == "first-cut"
    assert loaded.collections[0].downloaded_at.startswith("2026-11-27T")
    assert loaded.favorites == ["KYP5"]
    assert loaded.recently_used == ["BR8G", "KYP5"]
    assert loaded.content_browser is not None and loaded.content_browser.name == "mExtension"
    assert loaded.warnings == []


def test_every_installed_uid_resolves_to_its_template(setup):
    loaded = motionvfx.load_library(apps.find_final_cut_pro())
    roots = [library.user_template_root()]
    for item in loaded.items:
        if item.installed:
            resolved = library.resolve_template(item.uid, roots)
            assert resolved is not None and resolved[1] == item.path.resolve()


def test_store_is_read_from_a_copy_and_left_untouched(setup):
    store = setup["store"]
    before = hashlib.sha256(store.read_bytes()).hexdigest()
    siblings_before = sorted(path.name for path in store.parent.iterdir())

    motionvfx.read_store(store)

    assert hashlib.sha256(store.read_bytes()).hexdigest() == before
    assert sorted(path.name for path in store.parent.iterdir()) == siblings_before


def test_snapshot_sees_uncheckpointed_wal_rows(tmp_path):
    store = tmp_path / "With Spaces" / "Model.sqlite"
    writer = make_store(store, collections=COLLECTIONS, queue=QUEUE, favorites=[], recents=[],
                        wal=True)
    assert writer is not None
    try:
        assert Path(str(store) + "-wal").stat().st_size > 0
        loaded = motionvfx.read_store(store)
        assert [item.token for item in loaded.queue] == ["KYP5", "BR8G"]
    finally:
        writer.close()


def test_snapshot_copies_sidecars_and_opens_read_only(tmp_path):
    store = tmp_path / "Model.sqlite"
    writer = make_store(store, collections=[], queue=[], favorites=[], recents=[], wal=True)
    assert writer is not None
    try:
        scratch = tmp_path / "copy"
        scratch.mkdir()
        copy_database(store, scratch)
        assert (scratch / "Model.sqlite-wal").is_file()
        with read_only_snapshot(store) as connection, pytest.raises(sqlite3.OperationalError):
            connection.execute("CREATE TABLE nope (x)")
    finally:
        writer.close()


def test_snapshot_rolls_back_a_hot_journal_left_by_an_unfinished_write(tmp_path):
    # Final Cut library stores use a rollback journal. While a write is in
    # progress the main file already holds uncommitted pages and the
    # ``-journal`` holds the originals; the snapshot must show the last
    # committed state, not the torn one.
    store = tmp_path / "Event Store" / "CurrentVersion.fcpevent"
    store.parent.mkdir()
    writer = sqlite3.connect(store, isolation_level=None)
    try:
        writer.execute("CREATE TABLE item (id INTEGER PRIMARY KEY, value TEXT)")
        writer.executemany("INSERT INTO item (value) VALUES (?)", [("old" * 50,)] * 2000)
        writer.execute("PRAGMA cache_size = 1")  # force uncommitted pages to spill
        writer.execute("BEGIN")
        writer.execute("UPDATE item SET value = ?", ("new" * 50,))
        journal = store.with_name(store.name + "-journal")
        assert journal.is_file()
        with read_only_snapshot(store) as connection:
            values = connection.execute(
                "SELECT substr(value, 1, 3), count(*) FROM item GROUP BY 1"
            ).fetchall()
            with pytest.raises(sqlite3.OperationalError):
                connection.execute("CREATE TABLE nope (x)")
        assert values == [("old", 2000)]
        assert journal.is_file()  # the original journal is left alone
        writer.execute("ROLLBACK")
    finally:
        writer.close()


def test_missing_store_app_and_folder_are_warnings(tmp_path, monkeypatch):
    monkeypatch.setattr(utility_paths, "motion_templates_dir", lambda: tmp_path / "none")
    monkeypatch.setattr(motionvfx, "store_path", lambda home=None: tmp_path / "Model.sqlite")
    monkeypatch.setattr(apps, "find_final_cut_pro", lambda **_: None)

    outcome = server.fcp_list_motionvfx()

    result = outcome.structured
    assert result.items == [] and result.plugins == [] and result.store_found is False
    assert result.final_cut_path is None
    assert len(result.warnings) == 3
    assert any("not installed" in warning for warning in result.warnings)


def test_app_without_motionvfx_and_unreadable_store_are_warnings(tmp_path, monkeypatch):
    app = make_final_cut(tmp_path / "Applications", motionvfx=False, cloud=False)
    store = tmp_path / "Model.sqlite"
    store.write_bytes(b"not a database")
    monkeypatch.setattr(utility_paths, "motion_templates_dir", lambda: tmp_path / "none")
    monkeypatch.setattr(motionvfx, "store_path", lambda home=None: store)
    monkeypatch.setattr(apps, "find_final_cut_pro", lambda **_: app)

    warnings = server.fcp_list_motionvfx().structured.warnings

    assert any("No bundled MotionVFX plug-ins" in warning for warning in warnings)
    assert any("could not be read" in warning for warning in warnings)


def test_tool_filters_and_caps(setup):
    everything = server.fcp_list_motionvfx().structured
    assert everything.total == 4 and everything.installed_total == 3
    assert everything.notes and "FxPlug" in everything.notes[0]
    assert {plugin.name for plugin in everything.plugins} == {"mFilmLook", "mOSC 2"}

    installed = server.fcp_list_motionvfx(installed_only=True).structured
    assert all(item.installed and item.uid for item in installed.items)
    assert installed.total == 3

    titles = server.fcp_list_motionvfx(kind="titles").structured
    assert {item.token for item in titles.items} == {"4KMN", "BR8G"}

    by_plugin = server.fcp_list_motionvfx(query="mfilmlook").structured
    assert [item.name for item in by_plugin.items] == ["Film Look"]

    capped = server.fcp_list_motionvfx(limit=1)
    assert capped.structured.truncated is True and len(capped.structured.items) == 1
    assert "4 MotionVFX items match (3 installed)" in capped.text


@pytest.mark.parametrize("kwargs", [{"kind": "Sounds"}, {"limit": 0}, {"limit": True}])
def test_tool_rejects_bad_filters(setup, kwargs):
    with pytest.raises(FCPMCPError) as caught:
        server.fcp_list_motionvfx(**kwargs)
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS


def test_split_token():
    assert motionvfx.split_token("Split Screen KYP5") == ("Split Screen", "KYP5")
    assert motionvfx.split_token("Glow") == ("Glow", None)
    assert motionvfx.split_token("Lower third abcd") == ("Lower third abcd", None)


_REAL_APP = find_final_cut_pro()
_REAL_STORE = motionvfx.store_path()


@pytest.mark.skipif(
    _REAL_APP is None or not motionvfx.bundled_plugins(_REAL_APP),
    reason="Final Cut Pro Creator Studio with bundled MotionVFX plug-ins is not installed",
)
def test_live_motionvfx_library_is_consistent():
    loaded = motionvfx.load_library(_REAL_APP)

    assert loaded.plugins
    assert all(plugin.bundle_id.startswith("com.apple.motionvfx.") for plugin in loaded.plugins)
    roots = [library.user_template_root()]
    for item in loaded.items:
        if item.installed:
            assert item.uid and item.uid.startswith("~/")
            assert library.resolve_template(item.uid, roots) is not None
        else:
            assert item.uid is None and item.queued
    if _REAL_STORE.is_file():
        assert loaded.store_found
