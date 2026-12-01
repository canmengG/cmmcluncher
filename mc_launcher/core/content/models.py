"""Constants, dataclasses, and pure parsing/selection helpers for content."""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from ... import APP_VERSION
from ..errors import LauncherError, VersionError
from ..net import CONTENT_HOSTS, DownloadError, human_size, validate_url
from ..safety import normalise_sha1, safe_component, safe_relative_path

CONTENT_TYPES: dict[str, str] = {
    "mod": "Mod",
    "modpack": "整合包",
    "datapack": "数据包",
    "resourcepack": "资源包",
    "shader": "光影包",
}
CONTENT_TYPE_ORDER = ("mod", "modpack", "datapack", "resourcepack", "shader")

SOURCE_MODRINTH = "modrinth"
SOURCE_CURSEFORGE = "curseforge"
SOURCE_LABELS = {SOURCE_MODRINTH: "Modrinth", SOURCE_CURSEFORGE: "CurseForge"}

MODRINTH_API = "https://api.modrinth.com/v2"
CURSEFORGE_API = "https://api.curseforge.com/v1"

SORT_OPTIONS = (
    ("relevance", "相关度"),
    ("downloads", "下载量"),
    ("follows", "关注数"),
    ("updated", "最近更新"),
)

MAX_SEARCH_LIMIT = 50
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_TAG_BYTES = 4 * 1024 * 1024
TAGS_TTL_SECONDS = 6 * 60 * 60
MAX_VERSIONS = 2000
MAX_ZIP_ENTRIES = 20000
MAX_ZIP_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
MAX_ZIP_FILE_BYTES = 1024 * 1024 * 1024
MAX_MRPACK_INDEX_BYTES = 4 * 1024 * 1024
MAX_MRPACK_FILES = 5000
MAX_CONTENT_FILE_BYTES = 2 * 1024 * 1024 * 1024
MAX_FILENAME_LENGTH = 180

SIDECAR_NAME = ".mc-launcher-content.json"
SIDECAR_SCHEMA = 1
MODPACK_MARKER_NAME = ".mc-launcher-modpack.json"
MODPACK_MARKER_SCHEMA = 1
MODPACK_FORMAT_MODRINTH = "modrinth"
MODPACK_FORMAT_CURSEFORGE = "curseforge"
CURSEFORGE_MANUAL_LIST_NAME = "curseforge-manual-downloads.txt"
CURSEFORGE_MANIFEST_BATCH = 200
CURSEFORGE_MANIFEST_EXTENSIONS = (".jar", ".zip")

USER_AGENT = f"MinecraftLauncher/{APP_VERSION} (local; +https)"

CONTENT_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "mod": (".jar",),
    "resourcepack": (".zip",),
    "shader": (".zip",),
    "datapack": (".zip",),
    "modpack": (".mrpack", ".zip"),
}

MODRINTH_TYPE = {
    "mod": "mod",
    "modpack": "modpack",
    "datapack": "mod",  # Modrinth stores datapacks as mods with loader=datapack
    "resourcepack": "resourcepack",
    "shader": "shader",
}

CONTENT_LOADERS = ("fabric", "forge", "neoforge", "quilt")

CURSEFORGE_GAME_ID = 432
CURSEFORGE_CLASS_IDS = {
    "mod": 6,
    "modpack": 4471,
    "resourcepack": 12,
    "datapack": 6945,
    "shader": 6552,
}
CURSEFORGE_LOADER_IDS = {"forge": 1, "fabric": 4, "quilt": 5, "neoforge": 6}
CURSEFORGE_SORT_FIELDS = {
    "relevance": 2,
    "downloads": 6,
    "follows": 2,
    "updated": 3,
}
CURSEFORGE_TYPE_PATHS = {
    "mod": "mc-mods",
    "modpack": "modpacks",
    "resourcepack": "texture-packs",
    "shader": "shaders",
    "datapack": "mc-mods",
}
CURSEFORGE_DEPENDENCY_TYPES = {
    1: "embedded",
    2: "optional",
    3: "required",
    4: "tool",
    5: "incompatible",
    6: "include",
}


class ContentError(LauncherError):
    """A content request, plan or install failed."""


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ContentCategory:
    name: str
    project_type: str
    header: str = ""
    icon: str = ""
    id: str = ""

    @property
    def display(self) -> str:
        return self.name


@dataclass(frozen=True)
class ContentGameVersion:
    version: str
    version_type: str = ""
    date: datetime | None = None


@dataclass(frozen=True)
class ContentFile:
    filename: str
    url: str
    size: int = 0
    sha1: str = ""
    sha512: str = ""
    primary: bool = False

    @property
    def has_hash(self) -> bool:
        return bool(self.sha1)


@dataclass(frozen=True)
class ContentDependency:
    project_id: str
    dependency_type: str
    version_id: str = ""
    file_name: str = ""
    title: str = ""

    @property
    def type_label(self) -> str:
        return {
            "required": "必需",
            "optional": "可选",
            "incompatible": "不兼容",
            "embedded": "内置",
            "tool": "工具",
            "include": "包含",
        }.get(self.dependency_type, self.dependency_type or "未知")


@dataclass(frozen=True)
class ContentVersion:
    id: str
    project_id: str
    version_number: str
    name: str
    game_versions: tuple[str, ...]
    loaders: tuple[str, ...]
    version_type: str
    date_published: datetime | None
    downloads: int
    files: tuple[ContentFile, ...] = ()
    dependencies: tuple[ContentDependency, ...] = ()
    source: str = SOURCE_MODRINTH

    @property
    def primary_file(self) -> ContentFile | None:
        for item in self.files:
            if item.primary:
                return item
        return self.files[0] if self.files else None

    @property
    def size_bytes(self) -> int:
        item = self.primary_file
        return item.size if item else 0

    @property
    def date_text(self) -> str:
        if self.date_published is None:
            return "未知"
        return self.date_published.astimezone().strftime("%Y-%m-%d")

    @property
    def type_label(self) -> str:
        return {"release": "release", "beta": "beta", "alpha": "alpha"}.get(
            self.version_type, self.version_type or "未知"
        )

    @property
    def game_version_text(self) -> str:
        return ", ".join(self.game_versions[:4]) + (
            " …" if len(self.game_versions) > 4 else ""
        )

    @property
    def loader_text(self) -> str:
        return ", ".join(self.loaders) if self.loaders else "—"


@dataclass(frozen=True)
class ContentProject:
    id: str
    slug: str
    title: str
    description: str
    author: str
    project_type: str
    categories: tuple[str, ...]
    downloads: int
    follows: int
    date_modified: datetime | None
    icon_url: str = ""
    page_url: str = ""
    latest_version: str = ""
    source: str = SOURCE_MODRINTH

    @property
    def type_label(self) -> str:
        return CONTENT_TYPES.get(self.project_type, self.project_type or "未知")

    @property
    def date_text(self) -> str:
        if self.date_modified is None:
            return "未知"
        return self.date_modified.astimezone().strftime("%Y-%m-%d")

    @property
    def category_text(self) -> str:
        return ", ".join(self.categories[:4])


@dataclass
class ContentSearchResult:
    projects: list[ContentProject]
    total: int
    offset: int = 0
    limit: int = 20
    source: str = SOURCE_MODRINTH


@dataclass(frozen=True)
class ContentInstallPlan:
    project: ContentProject
    version: ContentVersion
    file: ContentFile
    content_type: str
    game_root: Path
    target_dir: Path
    dest: Path
    overwrite: bool = False
    replace_path: Path | None = None

    @property
    def size(self) -> int:
        return self.file.size

    @property
    def sha1(self) -> str:
        return self.file.sha1

    @property
    def url(self) -> str:
        return self.file.url

    @property
    def filename(self) -> str:
        return self.dest.name


@dataclass
class ContentInstallOutcome:
    plan: ContentInstallPlan
    downloaded_bytes: int = 0
    already_installed: bool = False
    sidecar: Path | None = None

    @property
    def message(self) -> str:
        if self.already_installed:
            return f"文件已存在且 SHA-1 一致：{self.plan.dest}"
        return f"已安装：{self.plan.dest}"


@dataclass
class ContentProgress:
    phase: str = ""
    current: str = ""
    downloaded: int = 0
    total: int = 0
    files_done: int = 0
    files_total: int = 0

    @property
    def fraction(self) -> float:
        if self.total <= 0:
            return 0.0
        return max(0.0, min(1.0, self.downloaded / self.total))


@dataclass(frozen=True)
class WorldInfo:
    path: Path
    name: str


@dataclass
class ModpackFile:
    path: Path
    urls: tuple[str, ...]
    sha1: str
    sha512: str = ""
    size: int = 0
    env_client: str = "required"
    env_server: str = "required"

    @property
    def client_supported(self) -> bool:
        return self.env_client not in ("unsupported",)


@dataclass(frozen=True)
class CurseForgeManifestFile:
    project_id: int
    file_id: int
    required: bool = True

    @property
    def manual_url(self) -> str:
        return f"https://www.curseforge.com/projects/{self.project_id}/files/{self.file_id}"


@dataclass
class ModpackIndex:
    archive: Path
    format_version: int
    name: str
    version_id: str
    dependencies: dict[str, str]
    files: list[ModpackFile]
    has_overrides: bool = False
    has_client_overrides: bool = False
    format: str = MODPACK_FORMAT_MODRINTH
    overrides_dir: str = "overrides"
    curseforge_files: list[CurseForgeManifestFile] = field(default_factory=list)

    @property
    def minecraft_version(self) -> str:
        return self.dependencies.get("minecraft", "")

    @property
    def loader_summary(self) -> str:
        parts: list[str] = []
        for key, label in (
            ("fabric-loader", "Fabric"),
            ("forge", "Forge"),
            ("neoforge", "NeoForge"),
            ("quilt-loader", "Quilt"),
        ):
            if self.dependencies.get(key):
                parts.append(f"{label} {self.dependencies[key]}")
        if not parts and self.dependencies.get("unknown-loader"):
            return str(self.dependencies["unknown-loader"])
        return " / ".join(parts) if parts else "未声明加载器"

    @property
    def format_label(self) -> str:
        if self.format == MODPACK_FORMAT_CURSEFORGE:
            return "CurseForge manifest.json"
        return "Modrinth .mrpack"


@dataclass(frozen=True)
class ModpackPlan:
    index: ModpackIndex
    game_root: Path
    instance_dir: Path
    overwrite: bool = False
    # Optional launchable-instance fields.  Content-only installs (the legacy
    # ``<game>/modpacks`` layout and 0.6.0 loaders) leave these empty.
    version_dir: Path | None = None
    version_id: str = ""
    launchable: bool = False
    loader_label: str = ""


@dataclass
class ModpackOutcome:
    archive: Path
    instance_dir: Path
    index: ModpackIndex
    downloaded_files: int = 0
    downloaded_bytes: int = 0
    skipped_files: int = 0
    failed_files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    complete: bool = False
    version_dir: Path | None = None
    version_id: str = ""
    launchable: bool = False
    loader_label: str = ""
    manual_files: list[str] = field(default_factory=list)

    @property
    def message(self) -> str:
        status = "完成" if self.complete else "未完全完成"
        lines = [
            f"整合包{status}：{self.index.name} {self.index.version_id}",
            f"实例目录：{self.instance_dir}",
            f"下载 {self.downloaded_files} 个文件 / "
            f"{human_size(self.downloaded_bytes)}，跳过 {self.skipped_files} 个",
        ]
        if self.manual_files:
            lines.append(
                f"需手动处理：{len(self.manual_files)} 个 CurseForge 条目"
                f"（清单已写入 {CURSEFORGE_MANUAL_LIST_NAME}）"
            )
        if self.launchable and self.version_id:
            lines.append(f"可启动版本：{self.version_id}")
        else:
            lines.append("未创建可启动版本（仅整理整合包内容）")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SHA512_RE = re.compile(r"^[0-9a-f]{128}$")
_VERSIONISH_RE = re.compile(r"^[0-9][0-9A-Za-z._\-+ ]{0,63}$")


def _clean_id(value: object, what: str) -> str:
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        raise ContentError(f"{what} 无效。")
    text = value.strip()
    if not _ID_RE.fullmatch(text):
        raise ContentError(f"{what} 无效：{value!r}")
    return text


def _optional_int(value: object, default: int = 0, *, maximum: int | None = None) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        result = value
    elif isinstance(value, float):
        result = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        result = int(value.strip())
    else:
        return default
    if result < 0:
        return default
    if maximum is not None and result > maximum:
        return maximum
    return result


def _optional_text(value: object, *, maximum: int = 4000) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:maximum]


def _string_list(value: object, *, maximum: int = 64, item_length: int = 80) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or len(text) > item_length or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= maximum:
            break
    return tuple(result)


def parse_content_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _sha1_or_empty(value: object) -> str:
    try:
        return normalise_sha1(value, what="内容文件 SHA-1")
    except VersionError:
        return ""


def _sha512_or_empty(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    return text if _SHA512_RE.fullmatch(text) else ""


def _validate_content_url(url: object, *, what: str = "内容下载地址") -> str:
    if not isinstance(url, str) or not url:
        raise ContentError(f"{what}为空。")
    try:
        validate_url(url, CONTENT_HOSTS, check_dns=False)
    except DownloadError as exc:
        raise ContentError(f"{what}不安全或不支持：{exc}") from exc
    return url


def _safe_rel(value: object, *, what: str = "内容文件路径") -> Path:
    try:
        return safe_relative_path(value, what=what)
    except VersionError as exc:
        raise ContentError(str(exc)) from exc


def sanitize_content_filename(filename: object, content_type: str) -> str:
    """Return a single safe filename with an extension allowed for the type."""
    if content_type not in CONTENT_EXTENSIONS:
        raise ContentError(f"未知内容类型：{content_type}")
    if not isinstance(filename, str) or not filename.strip():
        raise ContentError("内容文件名无效。")
    # Never trust a path from a remote API: keep the last component only, then
    # apply the same rules used for version folders.
    name = filename.replace("\\", "/").split("/")[-1].strip()
    if not name:
        raise ContentError("内容文件名为空。")
    try:
        name = safe_component(name, what="内容文件名", max_length=MAX_FILENAME_LENGTH)
    except VersionError as exc:
        raise ContentError(str(exc)) from exc
    if name.startswith("."):
        raise ContentError(f"内容文件名不能是隐藏文件：{filename!r}")
    extension = Path(name).suffix.lower()
    if extension not in CONTENT_EXTENSIONS[content_type]:
        allowed = " / ".join(CONTENT_EXTENSIONS[content_type])
        raise ContentError(
            f"文件扩展名 {extension or '（无）'} 不适合 {CONTENT_TYPES[content_type]}；"
            f"允许：{allowed}"
        )
    return name


def _project_page_url(source: str, project_type: str, slug: str) -> str:
    if not slug:
        return ""
    if source == SOURCE_MODRINTH:
        path = {
            "mod": "mod",
            "modpack": "modpack",
            "resourcepack": "resourcepack",
            "shader": "shader",
            "datapack": "datapack",
        }.get(project_type, project_type or "mod")
        return f"https://modrinth.com/{path}/{urllib.parse.quote(slug)}"
    path = CURSEFORGE_TYPE_PATHS.get(project_type, "mc-mods")
    return f"https://www.curseforge.com/minecraft/{path}/{urllib.parse.quote(slug)}"



# ---------------------------------------------------------------------------
# Facets and version selection
# ---------------------------------------------------------------------------


def build_facets(
    content_type: str,
    game_version: str = "",
    loader: str = "",
    category: str = "",
) -> list[list[str]]:
    """Build Modrinth search facets for one content type.

    Datapacks are stored by Modrinth as ``project_type=mod`` and must be
    selected with ``loaders:datapack``; using ``project_type:datapack`` returns
    ordinary mods (verified 2026-10-31).
    """
    if content_type not in CONTENT_TYPES:
        raise ContentError(f"未知内容类型：{content_type}")
    facets: list[list[str]] = [[f"project_type:{MODRINTH_TYPE[content_type]}"]]
    if content_type == "datapack":
        facets.append(["loaders:datapack"])
    if game_version.strip():
        facets.append([f"versions:{game_version.strip()}"])
    loader_key = loader.strip().lower()
    if loader_key and content_type in ("mod", "modpack"):
        facets.append([f"categories:{loader_key}"])
    category_key = category.strip()
    if category_key:
        facets.append([f"categories:{category_key}"])
    return facets


def select_best_version(
    versions: Sequence[ContentVersion],
    game_version: str | None = None,
    loader: str | None = None,
    channel: str = "release",
) -> ContentVersion | None:
    """Pick the preferred version, while the UI still lets users override it.

    ``release`` prefers release builds but falls back to beta/alpha when no
    release matches, because a hard filter would hide the only usable build for
    many old Minecraft versions.
    """
    game_version = (game_version or "").strip()
    loader_key = (loader or "").strip().lower()

    def matches(version: ContentVersion) -> bool:
        if game_version and game_version not in version.game_versions:
            return False
        if loader_key:
            if loader_key not in {item.lower() for item in version.loaders}:
                return False
        return True

    pool = [item for item in versions if matches(item)]
    if not pool:
        return None

    def date_key(version: ContentVersion) -> datetime:
        return version.date_published or datetime.min.replace(tzinfo=timezone.utc)

    if channel == "latest":
        return max(pool, key=lambda item: (date_key(item), item.downloads))
    releases = [item for item in pool if item.version_type == "release"]
    preferred = releases or pool
    return max(preferred, key=lambda item: (date_key(item), item.downloads))




def content_type_label(content_type: str) -> str:
    return CONTENT_TYPES.get(content_type, content_type or "未知")


def _clamp_limit(limit: int) -> int:
    return max(1, min(MAX_SEARCH_LIMIT, int(limit)))
