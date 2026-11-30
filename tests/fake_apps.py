"""Synthetic Final Cut Pro bundles, MotionVFX stores, and library databases for tests.

Nothing here reads the real machine: every bundle, template folder and SQLite
store is created under ``tmp_path``.
"""

from __future__ import annotations

import json
import plistlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from fcp_mcp.utils.apps import InstalledApp

FILM_LOOK_UUID = "D71CA750-93AD-4872-B6CA-9B9A40946D36"
FILM_LOOK_OSC_UUID = "EB98B222-ADC1-4CCA-9E0B-468579DBF252"
OSC_UUID = "65977454-CB0F-4323-89A9-B68139428B4C"
APPLE_FILTER_UUID = "D995BBCF-F766-4950-89D5-7A4828CD9B6F"
CLOUD_EFFECT_UUID = "3C001C44-127B-4BC7-A47F-4C3A088BA972"
CLOUD_TITLE_UUID = "96D59AA7-9F9A-497A-ACED-2CD41239583B"


def write_plist(path: Path, data: dict[str, Any], *, binary: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        plistlib.dumps(data, fmt=plistlib.FMT_BINARY if binary else plistlib.FMT_XML)
    )
    return path


def _plugin_kit(plugins: Path, folder: str, bundle_id: str, entries: list[dict[str, Any]],
                strings: dict[str, str]) -> None:
    kit = plugins / folder
    write_plist(
        kit / "Contents/Info.plist",
        {
            "CFBundleIdentifier": bundle_id,
            "CFBundleShortVersionString": "4.0",
            "ProPlugPlugInGroupList": [
                {"groupName": "MotionVFX", "uuid": "398B8419-7A6D-4B77-BE6E-D8DDD5BE1A6F"},
                {"groupName": "Utilities", "uuid": "4BA8A261-D7BF-4A14-A85B-5715B8906FAD"},
            ],
            "ProPlugPlugInList": entries,
        },
    )
    write_plist(kit / "Contents/Resources/en.lproj/InfoPlist.strings", strings, binary=True)


def make_final_cut(root: Path, *, bundle_id: str = "com.apple.FinalCutApp",
                   motionvfx: bool = True, cloud: bool = True) -> InstalledApp:
    """A fake ``Final Cut Pro Creator Studio.app`` with optional MotionVFX and cloud content."""
    app = root / "Final Cut Pro Creator Studio.app"
    write_plist(
        app / "Contents/Info.plist",
        {
            "CFBundleIdentifier": bundle_id,
            "CFBundleExecutable": "Final Cut Pro",
            "CFBundleShortVersionString": "13.0",
        },
    )
    plugins = app / "Contents/PlugIns"
    plugins.mkdir(parents=True, exist_ok=True)
    if motionvfx:
        _plugin_kit(
            plugins,
            "mFilmLook Studio XPC Service.pluginkit",
            "com.apple.motionvfx.mfilmlook",
            [
                {
                    "displayName": "mFilmLook::FxPlug Name",
                    "uuid": FILM_LOOK_UUID,
                    "group": "398B8419-7A6D-4B77-BE6E-D8DDD5BE1A6F",
                    "protocolNames": ["FxFilter"],
                    "stringsFileName": "InfoPlist",
                },
                {
                    "displayName": "mFilmLookOSC::FxPlug Name",
                    "uuid": FILM_LOOK_OSC_UUID,
                    "group": "398B8419-7A6D-4B77-BE6E-D8DDD5BE1A6F",
                    "protocolNames": ["FxOnScreenControl"],
                    "supportedPlugins": [FILM_LOOK_UUID],
                    "stringsFileName": "InfoPlist",
                },
            ],
            {"mFilmLook::FxPlug Name": "mFilmLook"},
        )
        _plugin_kit(
            plugins,
            "mOSC 2 Studio XPC.pluginkit",
            "com.apple.motionvfx.mosc2",
            [
                {
                    "displayName": "mOSC::FxPlug Name 2",
                    "uuid": OSC_UUID,
                    "group": "4BA8A261-D7BF-4A14-A85B-5715B8906FAD",
                    "protocolNames": ["FxGenerator"],
                }
            ],
            {"mOSC::FxPlug Name 2": "mOSC 2"},
        )
        write_plist(
            plugins / "mExtension Studio.appex/Contents/Info.plist",
            {
                "CFBundleIdentifier": "com.apple.motionvfx.mextension.app",
                "CFBundleDisplayName": "mExtension",
                "CFBundleShortVersionString": "2.0",
            },
        )
    # An Apple plug-in that must never be reported as MotionVFX.
    write_plist(
        plugins / "InternalFiltersXPC.pluginkit/Contents/Info.plist",
        {
            "CFBundleIdentifier": "com.apple.InternalFiltersXPC",
            "ProPlugPlugInList": [{"displayName": "Blur", "uuid": APPLE_FILTER_UUID}],
        },
    )
    if cloud:
        registry = (
            app / "Contents/Resources/Bundled Package/VideoAppsFinalCutAppAssets/Assets"
            / "165840CB-2751-46F1-A78B-D5D7AAB8085F/AssetData/CatalogRegistry/Effects"
        )
        make_cloud_package(
            registry, CLOUD_EFFECT_UUID, "Stacked Vertical Halves.motneffect",
            name="Vertical Halves", category="Split Screen", theme="Split Stacked",
            localized={"pt_BR": "Metades Verticais"},
        )
        make_cloud_package(
            registry, CLOUD_TITLE_UUID, "Sidebar Title.motntitle",
            name="Sidebar Title", category="Sidebar", theme=None, localized={},
        )
        # Identifier mismatch: ignored.
        make_cloud_package(
            registry, "11111111-2222-3333-4444-555555555555", "Odd.motneffect",
            name="Odd", category="X", theme=None, localized={},
            identifier="99999999-2222-3333-4444-555555555555",
        )
    return InstalledApp(path=app, bundle_id=bundle_id, executable="Final Cut Pro", version="13.0")


def make_cloud_package(registry: Path, uuid: str, package_name: str, *, name: str,
                       category: str, theme: str | None, localized: dict[str, str],
                       version: tuple[int, int] = (1, 2), identifier: str | None = None) -> Path:
    package = registry / uuid / str(version[0]) / str(version[1]) / package_name
    info: dict[str, Any] = {
        "CFBundleIdentifier": identifier or uuid,
        "CFBundleShortVersionString": f"{version[0]}.{version[1]}",
        "com.apple.motion.package.name": name,
        "com.apple.motion.package.category": category,
        "com.apple.motion.package.creator": "Apple Inc.",
        "com.apple.motion.package.projectFilePath": f"Contents/{Path(package_name).stem}.moef",
    }
    if theme:
        info["com.apple.motion.package.theme"] = theme
    write_plist(package / "Contents/Info.plist", info)
    (package / "Contents" / f"{Path(package_name).stem}.moef").write_text(
        "<ozml/>", encoding="utf-8"
    )
    for locale, text in localized.items():
        strings = package / "Contents/Resources" / f"{locale}.lproj" / "InfoPlist.strings"
        strings.parent.mkdir(parents=True, exist_ok=True)
        strings.write_text(
            f'"com.apple.motion.package.category" = "Tela";\n'
            f'"com.apple.motion.package.name" = "{text}";\n',
            encoding="utf-8",
        )
    return package


def make_template(root: Path, relative: str, *, plugin_uuids: tuple[str, ...] = ()) -> Path:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    nodes = "".join(
        f'<scenenode name="Node{index}" id="{index + 10}" factoryID="8" '
        f'pluginUUID="{uuid}" pluginName="Plug"/>'
        for index, uuid in enumerate(plugin_uuids)
    )
    target.write_text(f'<ozml version="5.11"><scene>{nodes}</scene></ozml>', encoding="utf-8")
    return target


def make_store(path: Path, *, collections: list[dict[str, Any]], queue: list[dict[str, Any]],
               favorites: list[str], recents: list[str], wal: bool = False) -> sqlite3.Connection | None:
    """A MotionVFX ``Model.sqlite``; with ``wal=True`` the open connection is returned."""
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    if wal:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.executescript(
        """
        CREATE TABLE ZDOWNLOADEDCOLLECTION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER,
            Z_OPT INTEGER, ZORDERINDEX INTEGER, ZDOWNLOADEDDATE FLOAT, ZCOLLECTIONID VARCHAR,
            ZPAYLOAD BLOB);
        CREATE TABLE ZDOWNLOADQUEUEITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER,
            Z_OPT INTEGER, ZORDERINDEX INTEGER, ZURLBASE VARCHAR, ZPAYLOAD BLOB);
        CREATE TABLE ZFAVORITE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER,
            ZORDERINDEX INTEGER, ZTOKEN VARCHAR, ZPAYLOAD BLOB);
        CREATE TABLE ZRECENTLYUSED (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER,
            ZORDERINDEX INTEGER, ZTOKEN VARCHAR);
        CREATE TABLE ZUSERCOLLECTION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER,
            ZIDENTIFIER INTEGER, ZORDERINDEX INTEGER, ZCREATEDDATE FLOAT, ZNAME VARCHAR,
            ZPAYLOAD BLOB);
        """
    )
    for order, item in enumerate(collections):
        connection.execute(
            "INSERT INTO ZDOWNLOADEDCOLLECTION (ZORDERINDEX, ZDOWNLOADEDDATE, ZCOLLECTIONID, "
            "ZPAYLOAD) VALUES (?, ?, ?, ?)",
            (order, item["downloaded_date"], str(item["collection_id"]), json.dumps(item)),
        )
    for order, item in enumerate(queue):
        connection.execute(
            "INSERT INTO ZDOWNLOADQUEUEITEM (ZORDERINDEX, ZURLBASE, ZPAYLOAD) VALUES (?, ?, ?)",
            (order, "base", json.dumps(item).encode("utf-8")),
        )
    for order, token in enumerate(favorites):
        connection.execute(
            "INSERT INTO ZFAVORITE (ZORDERINDEX, ZTOKEN, ZPAYLOAD) VALUES (?, ?, ?)",
            (order, token, json.dumps({"token": token})),
        )
    for order, token in enumerate(recents):
        connection.execute(
            "INSERT INTO ZRECENTLYUSED (ZORDERINDEX, ZTOKEN) VALUES (?, ?)", (order, token)
        )
    connection.commit()
    if wal:
        return connection
    connection.close()
    return None


# ---------------------------------------------------------------------------
# Final Cut library databases
# ---------------------------------------------------------------------------

def keyed_archive(root: Any) -> bytes:
    """Encode ``root`` (dicts, lists, strings, numbers, None) as an NSKeyedArchiver plist."""
    objects: list[Any] = ["$null"]
    classes: dict[str, plistlib.UID] = {}

    def class_uid(name: str) -> plistlib.UID:
        if name not in classes:
            objects.append({"$classname": name, "$classes": [name, "NSObject"]})
            classes[name] = plistlib.UID(len(objects) - 1)
        return classes[name]

    def encode(value: Any) -> plistlib.UID:
        if value is None:
            return plistlib.UID(0)
        if isinstance(value, dict):
            index = len(objects)
            objects.append(None)
            keys = [encode(str(key)) for key in value]
            items = [encode(item) for item in value.values()]
            objects[index] = {
                "NS.keys": keys,
                "NS.objects": items,
                "$class": class_uid("NSDictionary"),
            }
            return plistlib.UID(index)
        if isinstance(value, list):
            index = len(objects)
            objects.append(None)
            items = [encode(item) for item in value]
            objects[index] = {"NS.objects": items, "$class": class_uid("NSArray")}
            return plistlib.UID(index)
        objects.append(value)
        return plistlib.UID(len(objects) - 1)

    top = encode(root)
    return plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$version": 100000,
            "$top": {"root": top},
            "$objects": objects,
        },
        fmt=plistlib.FMT_BINARY,
    )


class EventDatabase:
    """Builder for a minimal ``CurrentVersion.fcpevent`` Core Data store."""

    def __init__(self) -> None:
        self.rows: list[tuple[int, str | None, str]] = []
        self.links: list[tuple[int, int]] = []
        self.metadata: dict[int, bytes | None] = {}

    def add(self, kind: str, name: str | None = None, md: Any = ..., raw_md: bytes | None = None) -> int:
        pk = len(self.rows) + 1
        self.rows.append((pk, name, kind))
        if raw_md is not None:
            self.metadata[pk] = raw_md
        elif md is not ...:
            self.metadata[pk] = keyed_archive(md) if md is not None else None
        return pk

    def relate(self, parent: int, relation: str, *children: int,
               container: str = "NSSet") -> int:
        holder = self.add(container, relation)
        self.links.append((parent, holder))
        self.links.extend((holder, child) for child in children)
        return holder

    def clip(self, name: str, *, effects: list[dict[str, Any]] | None = None,
             intrinsic: tuple[str, ...] = ("FFHeColorEffect", "FFIntrinsicColorConformEffect"),
             kind: str = "FFAnchoredCollection") -> int:
        clip = self.add(kind, md={"displayName": name, "aoFlags": 16384})
        stack = self.add("FFEffectStack", md={"filterType": "video"})
        self.relate(clip, "videoEffects", stack)
        # Back reference from the stack to its clip: must never be followed.
        self.relate(stack, "persistedAnchoredObject", clip)
        if effects:
            applied = [
                self.add(effect.get("type", "FFMotionEffect"), md=effect["md"])
                for effect in effects
            ]
            self.relate(stack, "effects", *applied, container="NSArray")
        if intrinsic:
            built_in = [self.add(kind_name, md={}) for kind_name in intrinsic]
            self.relate(stack, "intrinsicEffects", *built_in, container="NSArray")
        return clip

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript(
                """
                CREATE TABLE ZCOLLECTION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER,
                    Z_OPT INTEGER, ZFLAGS INTEGER, ZCATALOG INTEGER, ZMETADATA INTEGER,
                    ZIDENTIFIER VARCHAR, ZNAME VARCHAR, ZTYPE VARCHAR);
                CREATE TABLE ZCOLLECTIONMD (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER,
                    Z_OPT INTEGER, ZCOLLECTION INTEGER, ZIDENTIFIER VARCHAR,
                    ZDICTIONARYDATA BLOB);
                CREATE TABLE Z_3CHILDCOLLECTIONS (Z_3PARENTCOLLECTIONS INTEGER,
                    Z_3CHILDCOLLECTIONS INTEGER,
                    PRIMARY KEY (Z_3PARENTCOLLECTIONS, Z_3CHILDCOLLECTIONS));
                """
            )
            connection.executemany(
                "INSERT INTO ZCOLLECTION (Z_PK, Z_ENT, ZNAME, ZTYPE) VALUES (?, 3, ?, ?)",
                self.rows,
            )
            connection.executemany(
                "INSERT INTO ZCOLLECTIONMD (ZCOLLECTION, ZDICTIONARYDATA) VALUES (?, ?)",
                list(self.metadata.items()),
            )
            connection.executemany(
                "INSERT INTO Z_3CHILDCOLLECTIONS VALUES (?, ?)", self.links
            )
            connection.commit()
        return path


def effect_md(name: str, uid: str, effect_type: str = "effect.video.filter") -> dict[str, Any]:
    return {"md": {"displayName": name, "effectID": uid, "effectType": effect_type,
                   "effectValues": {}}}
