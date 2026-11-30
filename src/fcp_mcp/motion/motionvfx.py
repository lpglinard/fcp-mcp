"""The user's MotionVFX library as Final Cut Pro Creator Studio sees it.

Final Cut Pro Creator Studio bundles MotionVFX FxPlug plug-ins
(``Contents/PlugIns/m*.pluginkit``, bundle ids ``com.apple.motionvfx.*``) and
the mExtension content browser (``mExtension Studio.appex``). Users reach
MotionVFX content through Motion templates the extension downloads into the
user Motion Templates folder,
``~/Movies/Motion Templates.localized/<Category>.localized/<Pack>/<Name TOKEN>/
<Name TOKEN>.<moti|moef|motr|motn>``; the templates embed the plug-ins as
``pluginUUID="..."``. The extension tracks downloads in a Core Data store,
``~/Library/Group Containers/PTN9T2S29T.com.apple.motionvfx/Model.sqlite``.

Final Cut drops ``FxPlug:<UUID>`` uids for these bundled plug-ins on FCPXML
import; apply MotionVFX through the templates' ``~/`` uids instead.

Everything here is read-only: the store is read through a private copy.
"""

from __future__ import annotations

import json
import plistlib
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..utils.apps import InstalledApp
from ..utils.sqlite_snapshot import read_only_snapshot
from ..utils.strings_file import read_strings
from . import library

MOTIONVFX_BUNDLE_PREFIX = "com.apple.motionvfx."
MOTIONVFX_FOLDERS = ("DesignStudio", "motionVFX Freebies")
STORE_RELATIVE = Path("Library/Group Containers/PTN9T2S29T.com.apple.motionvfx/Model.sqlite")
CONTENT_BROWSER_ID = "com.apple.motionvfx.mextension.app"
KIND_CATEGORIES = {
    "titles": "Titles",
    "effects": "Effects",
    "transitions": "Transitions",
    "generators": "Generators",
}
ON_SCREEN_CONTROL = "FxOnScreenControl"
MAX_SCAN_BYTES = 64 * 1024 * 1024
_TOKEN_FOLDER = re.compile(r"^(?P<name>.+) (?P<token>[A-Z0-9]{4})$")
_PLUGIN_UUID = re.compile(
    rb'pluginUUID="([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})"'
)


@dataclass(frozen=True)
class PlugIn:
    name: str
    uuid: str
    kind: str
    group: str | None
    bundle_id: str
    bundle_path: Path
    version: str | None
    companion_uuids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContentBrowser:
    name: str
    bundle_id: str
    path: Path
    version: str | None


@dataclass(frozen=True)
class StoreCollection:
    collection_id: str
    slug: str | None
    downloaded_at: str | None
    order: int | None


@dataclass(frozen=True)
class StoreItem:
    token: str
    name: str
    kind: str | None
    folder: str | None
    version: str | None


@dataclass
class Store:
    path: Path
    collections: list[StoreCollection] = field(default_factory=list)
    queue: list[StoreItem] = field(default_factory=list)
    favorites: list[str] = field(default_factory=list)
    recently_used: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MotionVFXItem:
    name: str
    token: str | None
    category: str | None
    folder: str | None
    installed: bool
    path: Path | None
    uid: str | None
    plugins: tuple[PlugIn, ...]
    queued: bool
    store_version: str | None
    favorite: bool


@dataclass
class MotionVFXLibrary:
    templates_dir: Path
    store_path: Path
    store_found: bool
    app: InstalledApp | None
    items: list[MotionVFXItem] = field(default_factory=list)
    plugins: list[PlugIn] = field(default_factory=list)
    content_browser: ContentBrowser | None = None
    collections: list[StoreCollection] = field(default_factory=list)
    favorites: list[str] = field(default_factory=list)
    recently_used: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def store_path(home: Path | None = None) -> Path:
    return (home if home is not None else Path.home()) / STORE_RELATIVE


def _read_plist(path: Path) -> dict[str, object] | None:
    try:
        with path.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _display_name(bundle: Path, entry: dict[str, object], fallback: str) -> str:
    key = _string(entry.get("displayName")) or fallback
    table = _string(entry.get("stringsFileName")) or "InfoPlist"
    for lproj in ("en.lproj", "Base.lproj"):
        strings = read_strings(bundle / "Contents/Resources" / lproj / f"{table}.strings")
        if strings and strings.get(key):
            return strings[key]
    return key.split("::")[0] if "::" in key else key


def bundled_plugins(app: InstalledApp | None) -> list[PlugIn]:
    """MotionVFX FxPlug plug-ins inside the Final Cut bundle (on-screen controls folded in)."""
    if app is None:
        return []
    try:
        kits = sorted((app.path / "Contents/PlugIns").glob("*.pluginkit"))
    except OSError:
        return []
    plugins: list[PlugIn] = []
    for kit in kits:
        info = _read_plist(kit / "Contents/Info.plist")
        if info is None:
            continue
        bundle_id = _string(info.get("CFBundleIdentifier")) or ""
        if not bundle_id.startswith(MOTIONVFX_BUNDLE_PREFIX):
            continue
        groups = {
            str(group.get("uuid")): str(group.get("groupName"))
            for group in info.get("ProPlugPlugInGroupList") or []
            if isinstance(group, dict)
        }
        entries = [e for e in info.get("ProPlugPlugInList") or [] if isinstance(e, dict)]
        companions: dict[str, list[str]] = {}
        for entry in entries:
            if ON_SCREEN_CONTROL in (entry.get("protocolNames") or []):
                for supported in entry.get("supportedPlugins") or []:
                    if isinstance(supported, str) and _string(entry.get("uuid")):
                        companions.setdefault(supported.upper(), []).append(
                            str(entry["uuid"]).upper()
                        )
        for entry in entries:
            uuid = _string(entry.get("uuid"))
            protocols = [p for p in entry.get("protocolNames") or [] if isinstance(p, str)]
            if uuid is None or ON_SCREEN_CONTROL in protocols:
                continue
            kind = protocols[0].removeprefix("Fx").lower() if protocols else "unknown"
            plugins.append(
                PlugIn(
                    name=_display_name(kit, entry, kit.stem),
                    uuid=uuid.upper(),
                    kind=kind,
                    group=groups.get(str(entry.get("group"))),
                    bundle_id=bundle_id,
                    bundle_path=kit,
                    version=_string(info.get("CFBundleShortVersionString")),
                    companion_uuids=tuple(companions.get(uuid.upper(), [])),
                )
            )
    return plugins


def content_browser(app: InstalledApp | None) -> ContentBrowser | None:
    """The mExtension workflow extension that downloads MotionVFX templates."""
    if app is None:
        return None
    try:
        extensions = sorted((app.path / "Contents/PlugIns").glob("*.appex"))
    except OSError:
        return None
    for extension in extensions:
        info = _read_plist(extension / "Contents/Info.plist")
        if info is not None and info.get("CFBundleIdentifier") == CONTENT_BROWSER_ID:
            return ContentBrowser(
                name=_string(info.get("CFBundleDisplayName")) or extension.stem,
                bundle_id=CONTENT_BROWSER_ID,
                path=extension,
                version=_string(info.get("CFBundleShortVersionString")),
            )
    return None


def _payload(raw: object) -> dict[str, object]:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if not isinstance(raw, str):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _unix_date(value: object) -> str | None:
    """The store writes Unix timestamps (not Core Data's 2001 epoch) in ZDOWNLOADEDDATE."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def read_store(path: Path) -> Store:
    """Read the mExtension store through a private read-only copy.

    Raises ``sqlite3.Error`` or ``OSError`` when the store cannot be copied or read.
    """
    store = Store(path=path)
    with read_only_snapshot(path) as connection:
        tables = _tables(connection)
        if "ZDOWNLOADEDCOLLECTION" in tables:
            for order, downloaded, collection_id, payload in connection.execute(
                "SELECT ZORDERINDEX, ZDOWNLOADEDDATE, ZCOLLECTIONID, ZPAYLOAD "
                "FROM ZDOWNLOADEDCOLLECTION ORDER BY ZORDERINDEX"
            ):
                data = _payload(payload)
                store.collections.append(
                    StoreCollection(
                        collection_id=str(collection_id or data.get("collection_id") or ""),
                        slug=_string(data.get("collection_slug")),
                        downloaded_at=_unix_date(
                            downloaded if downloaded is not None else data.get("downloaded_date")
                        ),
                        order=order if isinstance(order, int) else None,
                    )
                )
        if "ZDOWNLOADQUEUEITEM" in tables:
            for (payload,) in connection.execute(
                "SELECT ZPAYLOAD FROM ZDOWNLOADQUEUEITEM ORDER BY ZORDERINDEX"
            ):
                data = _payload(payload)
                token = _string(data.get("token"))
                if token is None:
                    continue
                version = data.get("version")
                store.queue.append(
                    StoreItem(
                        token=token,
                        name=_string(data.get("name")) or token,
                        kind=_string(data.get("kind")),
                        folder=_string(data.get("folder")),
                        version=str(version) if version is not None else None,
                    )
                )
        # Table names come from this fixed list, never from input.
        token_queries = (
            ("ZFAVORITE", "SELECT ZTOKEN FROM ZFAVORITE ORDER BY ZORDERINDEX", store.favorites),
            (
                "ZRECENTLYUSED",
                "SELECT ZTOKEN FROM ZRECENTLYUSED ORDER BY ZORDERINDEX",
                store.recently_used,
            ),
        )
        for table, query, target in token_queries:
            if table in tables:
                target.extend(str(token) for (token,) in connection.execute(query) if token)
    return store


def split_token(folder_name: str) -> tuple[str, str | None]:
    """``"Split Screen KYP5"`` -> ``("Split Screen", "KYP5")``."""
    match = _TOKEN_FOLDER.match(folder_name)
    if match is None:
        return folder_name, None
    return match.group("name"), match.group("token")


def embedded_plugin_uuids(template: Path) -> set[str]:
    """``pluginUUID`` values in a Motion template (regex scan, no XML parse)."""
    try:
        if template.stat().st_size > MAX_SCAN_BYTES:
            return set()
        data = template.read_bytes()
    except OSError:
        return set()
    return {match.decode("ascii").upper() for match in _PLUGIN_UUID.findall(data)}


def _plugins_by_uuid(plugins: Iterable[PlugIn]) -> dict[str, PlugIn]:
    index: dict[str, PlugIn] = {}
    for plugin in plugins:
        index[plugin.uuid] = plugin
        for companion in plugin.companion_uuids:
            index.setdefault(companion, plugin)
    return index


def installed_templates(
    root: library.TemplateRoot,
    plugins: Iterable[PlugIn],
) -> list[tuple[library.MotionTemplate, tuple[PlugIn, ...]]]:
    """User templates in a MotionVFX folder or embedding a bundled MotionVFX plug-in."""
    index = _plugins_by_uuid(plugins)
    found: list[tuple[library.MotionTemplate, tuple[PlugIn, ...]]] = []
    for template in library.scan_root(root):
        embedded: list[PlugIn] = []
        for uuid in sorted(embedded_plugin_uuids(template.path)):
            plugin = index.get(uuid)
            if plugin is not None and plugin not in embedded:
                embedded.append(plugin)
        if template.collection in MOTIONVFX_FOLDERS or embedded:
            found.append((template, tuple(embedded)))
    return found


def merge(
    installed: list[tuple[library.MotionTemplate, tuple[PlugIn, ...]]],
    store: Store | None,
) -> list[MotionVFXItem]:
    """One item per installed template, plus queued store items not installed."""
    queue = {item.token: item for item in store.queue} if store else {}
    favorites = set(store.favorites) if store else set()
    items: list[MotionVFXItem] = []
    installed_tokens: set[str] = set()
    for template, embedded in installed:
        name, token = split_token(template.path.parent.name)
        if token is None:
            name, token = split_token(template.name)
        queued = queue.get(token) if token else None
        if token:
            installed_tokens.add(token)
        items.append(
            MotionVFXItem(
                name=name,
                token=token,
                category=template.category,
                folder=template.collection,
                installed=True,
                path=template.path,
                uid=template.uid,
                plugins=embedded,
                queued=queued is not None,
                store_version=queued.version if queued else None,
                favorite=token in favorites if token else False,
            )
        )
    for token, queued in queue.items():
        if token in installed_tokens:
            continue
        items.append(
            MotionVFXItem(
                name=queued.name,
                token=token,
                category=KIND_CATEGORIES.get((queued.kind or "").lower()),
                folder=queued.folder,
                installed=False,
                path=None,
                uid=None,
                plugins=(),
                queued=True,
                store_version=queued.version,
                favorite=token in favorites,
            )
        )
    return items


def load_library(
    app: InstalledApp | None,
    *,
    templates_root: library.TemplateRoot | None = None,
    store: Path | None = None,
) -> MotionVFXLibrary:
    """Merge bundled plug-ins, installed templates, and the mExtension store."""
    root = templates_root if templates_root is not None else library.user_template_root()
    path = store if store is not None else store_path()
    result = MotionVFXLibrary(
        templates_dir=root.path,
        store_path=path,
        store_found=path.is_file(),
        app=app,
    )
    if app is None:
        result.warnings.append(
            "Final Cut Pro is not installed; bundled MotionVFX plug-ins are not listed."
        )
    result.plugins = bundled_plugins(app)
    result.content_browser = content_browser(app)
    if app is not None and not result.plugins:
        result.warnings.append(
            f"No bundled MotionVFX plug-ins in {app.path.name} "
            "(they ship with Final Cut Pro Creator Studio)."
        )
    if not root.path.is_dir():
        result.warnings.append(f"Motion Templates folder not found: {root.path}")
        installed: list[tuple[library.MotionTemplate, tuple[PlugIn, ...]]] = []
    else:
        installed = installed_templates(root, result.plugins)
    loaded: Store | None = None
    if result.store_found:
        try:
            loaded = read_store(path)
        except (sqlite3.Error, OSError) as error:
            result.warnings.append(f"MotionVFX store could not be read: {error}")
    else:
        result.warnings.append(f"MotionVFX store not found: {path}")
    if loaded is not None:
        result.collections = loaded.collections
        result.favorites = loaded.favorites
        result.recently_used = loaded.recently_used
    result.items = merge(installed, loaded)
    return result
