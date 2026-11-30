"""Apple content catalog ("Cloud:<UUID>") discovery and validation."""

from __future__ import annotations

import plistlib
from pathlib import Path
from xml.etree import ElementTree

import pytest

from fcp_mcp import server
from fcp_mcp.contracts import ErrorCode, FCPMCPError
from fcp_mcp.fcp_control import import_bridge as bridge
from fcp_mcp.motion import cloud, library
from fcp_mcp.utils import paths as utility_paths
from fcp_mcp.utils.apps import find_final_cut_pro
from fcp_mcp.utils.strings_file import parse_strings, read_strings
from tests.fake_apps import (
    CLOUD_EFFECT_UUID,
    CLOUD_TITLE_UUID,
    FILM_LOOK_OSC_UUID,
    FILM_LOOK_UUID,
    make_cloud_package,
    make_final_cut,
)


@pytest.fixture
def app(tmp_path: Path):
    return make_final_cut(tmp_path / "Applications")


def test_registry_roots_put_the_downloaded_copy_first(app, tmp_path):
    roots = cloud.registry_roots(app, home=tmp_path / "home")
    assert [root.kind for root in roots] == ["downloaded", "bundled"]
    assert roots[0].path == (
        tmp_path / "home/Library/Containers/com.apple.FinalCutApp/Data/Library/"
        "Application Support/Cloud Content.localized/Effects"
    )
    assert cloud.registry_roots(None) == []


def test_scan_lists_registry_packages_with_localized_names(app, tmp_path):
    templates = cloud.scan_registries(cloud.registry_roots(app, home=tmp_path), locales=["pt-BR"])
    by_uuid = {template.uuid: template for template in templates}

    assert set(by_uuid) == {CLOUD_EFFECT_UUID, CLOUD_TITLE_UUID}
    effect = by_uuid[CLOUD_EFFECT_UUID]
    assert effect.uid == f"Cloud:{CLOUD_EFFECT_UUID}"
    assert effect.category == "Effects" and effect.extension == ".motneffect"
    assert effect.name == "Vertical Halves"
    assert effect.localized_name == "Metades Verticais"
    assert (effect.catalog_category, effect.theme) == ("Split Screen", "Split Stacked")
    assert effect.bundled is True and effect.downloaded is False
    assert effect.project_file is not None and effect.project_file.is_file()
    title = by_uuid[CLOUD_TITLE_UUID]
    assert title.category == "Titles" and title.localized_name is None


def test_downloaded_newest_version_wins(app, tmp_path):
    downloaded = cloud.registry_roots(app, home=tmp_path)[0].path
    make_cloud_package(downloaded, CLOUD_EFFECT_UUID, "Stacked Vertical Halves.motneffect",
                       name="Vertical Halves", category="Split Screen", theme=None,
                       localized={}, version=(1, 1))
    make_cloud_package(downloaded, CLOUD_EFFECT_UUID, "Stacked Vertical Halves.motneffect",
                       name="Vertical Halves", category="Split Screen", theme=None,
                       localized={}, version=(1, 3))

    templates = cloud.scan_registries(cloud.registry_roots(app, home=tmp_path))
    effect = next(t for t in templates if t.uuid == CLOUD_EFFECT_UUID)

    assert effect.bundled and effect.downloaded
    assert effect.version == "1.3"
    assert effect.path.is_relative_to(downloaded)


def test_cloud_uid_shape():
    assert cloud.is_cloud_uid(f"Cloud:{CLOUD_EFFECT_UUID}")
    assert cloud.is_cloud_uid(f"Cloud:{CLOUD_EFFECT_UUID.lower()}")
    for bad in ("Cloud:", "Cloud:not-a-uuid", f"cloud:{CLOUD_EFFECT_UUID}",
                f"Cloud:{CLOUD_EFFECT_UUID}/x"):
        assert not cloud.is_cloud_uid(bad)


def test_cloud_templates_is_empty_without_final_cut(monkeypatch):
    monkeypatch.setattr(cloud, "find_final_cut_pro", lambda: None)
    assert cloud.cloud_templates() == []


def test_preferred_locales_reads_apple_languages(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert cloud.preferred_locales() == []
    preferences = tmp_path / "Library/Preferences/.GlobalPreferences.plist"
    preferences.parent.mkdir(parents=True)
    preferences.write_bytes(plistlib.dumps({"AppleLanguages": ["pt-BR", 3, "en"]}))
    assert cloud.preferred_locales() == ["pt-BR", "en"]


@pytest.fixture
def search_roots(app, tmp_path, monkeypatch):
    monkeypatch.setattr(utility_paths, "motion_templates_dir", lambda: tmp_path / "none")
    monkeypatch.setattr(library, "builtin_template_roots", list)
    monkeypatch.setattr(cloud, "find_final_cut_pro", lambda: app)
    monkeypatch.setattr(cloud, "preferred_locales", lambda: ["pt-BR"])
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")


def test_search_cloud_source_matches_localized_names(search_roots):
    outcome = server.fcp_search_motion_templates(query="metades", source="cloud")

    assert outcome.structured.total == 1
    record = outcome.structured.templates[0]
    assert record.source == "cloud"
    assert record.uid == f"Cloud:{CLOUD_EFFECT_UUID}"
    assert record.localized_name == "Metades Verticais"
    assert record.theme == "Split Stacked"
    assert record.bundled is True and record.downloaded is False
    assert record.group == ["Split Screen", "Split Stacked"]
    assert "Vertical Halves (Metades Verticais)" in outcome.text


def test_search_default_includes_cloud_and_category_filter(search_roots):
    titles = server.fcp_search_motion_templates(category="Titles")
    assert [t.uid for t in titles.structured.templates] == [f"Cloud:{CLOUD_TITLE_UUID}"]
    builtin_only = server.fcp_search_motion_templates(source="built-in")
    assert builtin_only.structured.total == 0


def _document(*effects: dict[str, str]) -> ElementTree.Element:
    root = ElementTree.Element("fcpxml", {"version": "1.11"})
    resources = ElementTree.SubElement(root, "resources")
    for index, attributes in enumerate(effects, start=1):
        ElementTree.SubElement(resources, "effect", {"id": f"r{index}", **attributes})
    return root


@pytest.fixture
def bridge_app(app, monkeypatch):
    monkeypatch.setattr(bridge, "template_roots", list)
    monkeypatch.setattr(bridge, "find_final_cut_pro", lambda: app)


def test_import_bridge_accepts_cloud_uids_listed_in_the_catalog(bridge_app):
    bridge.check_effects(_document({"name": "Halves", "uid": f"Cloud:{CLOUD_EFFECT_UUID}"}))
    bridge.check_effects(
        _document({"name": "Halves", "uid": f"Cloud:{CLOUD_EFFECT_UUID.lower()}"})
    )


@pytest.mark.parametrize(
    "uid",
    [
        "Cloud:00000000-0000-0000-0000-000000000000",
        # A typo in the last digit of a real catalog UUID.
        f"Cloud:{CLOUD_EFFECT_UUID[:-1]}0",
    ],
)
def test_import_bridge_reports_cloud_uids_missing_from_the_catalog(bridge_app, uid):
    with pytest.raises(FCPMCPError) as caught:
        bridge.check_effects(
            _document(
                {"name": "Halves", "uid": f"Cloud:{CLOUD_EFFECT_UUID}"},
                {"name": "Ghost", "uid": uid},
            )
        )
    assert caught.value.code is ErrorCode.DEPENDENCY_MISSING
    assert caught.value.details["missing"] == [f"Ghost ({uid}, not in the content catalog)"]


def test_import_bridge_reports_cloud_uids_missing_without_final_cut(monkeypatch):
    monkeypatch.setattr(bridge, "template_roots", list)
    monkeypatch.setattr(bridge, "find_final_cut_pro", lambda: None)
    with pytest.raises(FCPMCPError) as caught:
        bridge.check_effects(_document({"name": "Halves", "uid": f"Cloud:{CLOUD_EFFECT_UUID}"}))
    assert caught.value.code is ErrorCode.DEPENDENCY_MISSING


@pytest.mark.parametrize(
    "attributes",
    [
        {"uid": "Cloud:not-a-uuid"},
        {"uid": f"Cloud:{CLOUD_EFFECT_UUID}", "src": "file:///tmp/x.motneffect"},
        {"uid": f"FxPlug:{FILM_LOOK_UUID}"},
        {"uid": f"FxPlug:{FILM_LOOK_OSC_UUID.lower()}"},
    ],
)
def test_import_bridge_refuses_bad_cloud_and_motionvfx_fxplug_uids(bridge_app, attributes):
    with pytest.raises(FCPMCPError) as caught:
        bridge.check_effects(_document({"name": "X", **attributes}))
    assert caught.value.code is ErrorCode.UNSUPPORTED_CONTRACT


def test_import_bridge_still_accepts_other_fxplug_uids(bridge_app):
    bridge.check_effects(
        _document({"name": "Plug", "uid": "FxPlug:7E2022A5-202B-4EEB-A311-AC2B585D01B0"})
    )


def test_strings_parser_reads_text_utf16_and_plists(tmp_path):
    text = '/* c */\n"a" = "Tela \\"Dividida\\"";\n"url" = "https://x//y";\n'
    assert parse_strings(text.encode("utf-8")) == {"a": 'Tela "Dividida"', "url": "https://x//y"}
    assert parse_strings(text.encode("utf-16")) == parse_strings(text.encode("utf-8"))
    assert parse_strings(plistlib.dumps({"k": "v", "n": 1}, fmt=plistlib.FMT_BINARY)) == {
        "k": "v"
    }
    assert parse_strings(b"\xff\xfe\x00\xd8") == {}
    assert read_strings(tmp_path / "missing.strings") is None


_REAL_APP = find_final_cut_pro()
_REAL_CLOUD = cloud.scan_registries(cloud.registry_roots(_REAL_APP)) if _REAL_APP else []


@pytest.mark.skipif(not _REAL_CLOUD, reason="No Final Cut Pro content catalog on this Mac")
def test_live_cloud_catalog_lists_registry_effects():
    uids = {template.uid for template in _REAL_CLOUD}
    assert all(cloud.is_cloud_uid(uid) for uid in uids)
    assert {template.category for template in _REAL_CLOUD} <= set(library.CATEGORY_EXTENSIONS)
    vertical = next(
        (t for t in _REAL_CLOUD if t.uuid == CLOUD_EFFECT_UUID), None
    )
    if vertical is not None:
        assert vertical.category == "Effects" and vertical.name == "Vertical Halves"
