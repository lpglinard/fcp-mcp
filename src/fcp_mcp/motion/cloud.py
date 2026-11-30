"""Apple's cloud content catalog: effects Final Cut references as ``Cloud:<UUID>``.

Final Cut Pro Creator Studio ships a content catalog inside its bundle,
``Contents/Resources/Bundled Package/VideoAppsFinalCutAppAssets``, whose
``Assets/<asset id>/AssetData/CatalogRegistry/Effects/<UUID>/<n>/<n>/`` folders
hold Motion packages (``<Name>.motneffect``, ``.motntitle``,
``.motntransition``, ``.motngenerator``). Final Cut copies the registry into
``~/Library/Containers/<bundle id>/Data/Library/Application Support/
Cloud Content.localized/Effects``. Each package's ``Contents/Info.plist`` names
the package (``CFBundleIdentifier`` is the UUID) and its category and theme,
with translations in ``Contents/Resources/<locale>.lproj/InfoPlist.strings``.

An FCPXML ``<effect uid="Cloud:<UUID>">`` imports (verified for an effect,
"Vertical Halves"); titles, transitions and generators share the namespace
but have not been verified by an import.
"""

from __future__ import annotations

import plistlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ..utils.apps import InstalledApp, find_final_cut_pro
from ..utils.strings_file import read_strings

CLOUD_UID_PREFIX = "Cloud:"
CLOUD_UID = re.compile(
    r"^Cloud:[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$"
)
PACKAGE_CATEGORIES = {
    ".motneffect": "Effects",
    ".motntitle": "Titles",
    ".motntransition": "Transitions",
    ".motngenerator": "Generators",
}
_UUID = re.compile(r"^[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$")
_BUNDLED_ASSETS = Path("Contents/Resources/Bundled Package/VideoAppsFinalCutAppAssets")
_USER_CLOUD_CONTENT = Path(
    "Data/Library/Application Support/Cloud Content.localized/Effects"
)


@dataclass(frozen=True)
class RegistryRoot:
    kind: str  # "bundled" (inside the app) or "downloaded" (user container)
    path: Path


@dataclass(frozen=True)
class CloudTemplate:
    uuid: str
    category: str
    name: str
    localized_name: str | None
    catalog_category: str | None
    theme: str | None
    creator: str | None
    version: str | None
    path: Path
    project_file: Path | None
    bundled: bool
    downloaded: bool

    @property
    def uid(self) -> str:
        return CLOUD_UID_PREFIX + self.uuid.upper()

    @property
    def extension(self) -> str:
        return self.path.suffix


def is_cloud_uid(uid: str) -> bool:
    """``Cloud:`` followed by a UUID (the form Final Cut stores for catalog effects)."""
    return bool(CLOUD_UID.match(uid))


def registry_roots(app: InstalledApp | None, *, home: Path | None = None) -> list[RegistryRoot]:
    """Downloaded registry first (user copy), then the registries bundled in the app."""
    roots: list[RegistryRoot] = []
    if app is None:
        return roots
    user_home = home if home is not None else Path.home()
    roots.append(
        RegistryRoot(
            "downloaded",
            user_home / "Library/Containers" / app.bundle_id / _USER_CLOUD_CONTENT,
        )
    )
    assets = app.path / _BUNDLED_ASSETS / "Assets"
    try:
        bundled = sorted(assets.glob("*/AssetData/CatalogRegistry/Effects"))
    except OSError:
        bundled = []
    roots.extend(RegistryRoot("bundled", path) for path in bundled if path.is_dir())
    return roots


def preferred_locales() -> list[str]:
    """The user's preferred languages (``AppleLanguages``), e.g. ``["pt-BR"]``."""
    preferences = Path.home() / "Library/Preferences/.GlobalPreferences.plist"
    try:
        with preferences.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return []
    languages = data.get("AppleLanguages") if isinstance(data, dict) else None
    if not isinstance(languages, list):
        return []
    return [item for item in languages if isinstance(item, str)]


def _lproj_candidates(locales: Iterable[str]) -> list[str]:
    names: list[str] = []
    for locale in locales:
        normalized = locale.replace("-", "_")
        language = normalized.split("_")[0]
        for candidate in (normalized, locale, language):
            if candidate and candidate not in names:
                names.append(candidate)
    return names


def _read_plist(path: Path) -> dict[str, object] | None:
    try:
        with path.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _text(data: dict[str, object], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value else None


def _version_key(path: Path) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in path.parts[-3:-1])
    except ValueError:
        return (-1,)


def _packages(uuid_dir: Path) -> list[Path]:
    try:
        return [
            entry
            for entry in uuid_dir.glob("*/*/*")
            if entry.suffix in PACKAGE_CATEGORIES and entry.is_dir()
        ]
    except OSError:
        return []


def _localized_name(package: Path, lproj_names: list[str]) -> str | None:
    resources = package / "Contents/Resources"
    for name in lproj_names:
        strings = read_strings(resources / f"{name}.lproj" / "InfoPlist.strings")
        if strings and strings.get("com.apple.motion.package.name"):
            return strings["com.apple.motion.package.name"]
    return None


def _template(
    package: Path,
    uuid: str,
    lproj_names: list[str],
    *,
    bundled: bool,
    downloaded: bool,
) -> CloudTemplate | None:
    info = _read_plist(package / "Contents/Info.plist")
    if info is None:
        return None
    identifier = _text(info, "CFBundleIdentifier")
    if identifier is None or identifier.upper() != uuid.upper():
        return None
    name = _text(info, "com.apple.motion.package.name") or package.stem
    project = _text(info, "com.apple.motion.package.projectFilePath")
    project_file = package / project if project else None
    localized = _localized_name(package, lproj_names)
    return CloudTemplate(
        uuid=uuid.upper(),
        category=PACKAGE_CATEGORIES[package.suffix],
        name=name,
        localized_name=localized if localized and localized != name else None,
        catalog_category=_text(info, "com.apple.motion.package.category"),
        theme=_text(info, "com.apple.motion.package.theme"),
        creator=_text(info, "com.apple.motion.package.creator"),
        version=_text(info, "CFBundleShortVersionString")
        or _text(info, "com.apple.motion.package.version"),
        path=package,
        project_file=project_file if project_file and project_file.is_file() else None,
        bundled=bundled,
        downloaded=downloaded,
    )


def scan_registries(
    roots: Iterable[RegistryRoot],
    *,
    locales: Iterable[str] = (),
) -> list[CloudTemplate]:
    """One record per UUID; the downloaded copy wins over the bundled one."""
    lproj_names = _lproj_candidates(locales)
    found: dict[str, dict[str, Path]] = {}
    for root in roots:
        try:
            entries = sorted(root.path.iterdir()) if root.path.is_dir() else []
        except OSError:
            entries = []
        for uuid_dir in entries:
            if not _UUID.match(uuid_dir.name) or not uuid_dir.is_dir():
                continue
            packages = _packages(uuid_dir)
            if not packages:
                continue
            newest = max(packages, key=_version_key)
            found.setdefault(uuid_dir.name.upper(), {}).setdefault(root.kind, newest)
    templates: list[CloudTemplate] = []
    for uuid, locations in found.items():
        package = locations.get("downloaded") or locations["bundled"]
        template = _template(
            package,
            uuid,
            lproj_names,
            bundled="bundled" in locations,
            downloaded="downloaded" in locations,
        )
        if template is not None:
            templates.append(template)
    return sorted(templates, key=lambda item: (item.category, item.name.lower(), item.uuid))


def cloud_templates() -> list[CloudTemplate]:
    """Cloud catalog templates of the installed Final Cut Pro (empty when absent)."""
    app = find_final_cut_pro()
    if app is None:
        return []
    return scan_registries(registry_roots(app), locales=preferred_locales())
