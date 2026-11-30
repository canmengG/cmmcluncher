"""Local installed content inventory, safe toggle/removal, and manual update checks."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from .content import (
    MODRINTH_API,
    SOURCE_CURSEFORGE,
    SOURCE_MODRINTH,
    USER_AGENT,
    ContentError,
    ContentFile,
    ContentInstallPlan,
    ContentProject,
    ContentSource,
    ContentVersion,
    CurseForgeSource,
    ModrinthSource,
    _entry_path,
    _parse_modrinth_version,
    build_content_plan,
    content_type_label,
    default_target_dir,
    read_content_sidecar,
    select_best_version,
    validate_world_dir,
    write_content_sidecar,
)
from .net import DownloadError, human_size, sha1_file
from .safety import is_within

MANAGED_CONTENT_TYPES: tuple[str, ...] = (
    "mod",
    "resourcepack",
    "shader",
    "datapack",
)
DISABLED_SUFFIX = ".disabled"
_ALLOWED_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "mod": (".jar",),
    "resourcepack": (".zip",),
    "shader": (".zip",),
    "datapack": (".zip",),
}
MAX_HASH_LOOKUP_BYTES = 128 * 1024 * 1024
MODRINTH_HASH_BATCH = 50


def _is_link_like(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):  # type: ignore[attr-defined]
            return True
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _strip_disabled_suffix(filename: str) -> tuple[str, bool]:
    if filename.lower().endswith(DISABLED_SUFFIX):
        return filename[: -len(DISABLED_SUFFIX)], False
    return filename, True


def _is_managed_filename(filename: str, content_type: str) -> bool:
    if content_type not in _ALLOWED_EXTENSIONS:
        return False
    lowered = filename.lower()
    if lowered.endswith(".part") or ".part.seg" in lowered or lowered.endswith(".tmp"):
        return False
    active_name, _ = _strip_disabled_suffix(filename)
    return any(active_name.lower().endswith(ext) for ext in _ALLOWED_EXTENSIONS[content_type])


def resolve_content_dir(
    game_dir: Path,
    content_type: str,
    *,
    world_dir: Path | None = None,
) -> Path:
    """Resolve and validate the content target folder for ``content_type``."""
    if content_type not in MANAGED_CONTENT_TYPES:
        raise ContentError(f"不支持的本地管理类型：{content_type}")
    root = Path(game_dir).expanduser().resolve()
    checked_world = (
        validate_world_dir(world_dir)
        if content_type == "datapack" and world_dir is not None
        else None
    )
    return default_target_dir(root, content_type, checked_world)


def _assert_managed_file(item_path: Path, target_dir: Path) -> Path:
    if _is_link_like(target_dir):
        raise ContentError(f"拒绝访问符号链接或目录联接：{target_dir}")
    if _is_link_like(item_path):
        raise ContentError(f"拒绝操作符号链接或目录联接文件：{item_path.name}")
    try:
        target_resolved = target_dir.resolve()
        resolved = item_path.resolve()
    except OSError as exc:
        raise ContentError(f"文件路径无效：{item_path}") from exc
    if not is_within(target_resolved, resolved) or resolved.parent != target_resolved:
        raise ContentError(f"文件必须位于目标目录内：{item_path}")
    if not item_path.is_file():
        raise ContentError(f"文件不存在或不是普通文件：{item_path.name}")
    return resolved


@dataclass(frozen=True)
class InstalledItem:
    """One locally installed content archive (tracked in sidecar or manually added)."""

    path: Path
    filename: str
    active_filename: str
    content_type: str
    enabled: bool
    size_bytes: int
    modified: datetime | None
    sha1: str = ""
    source: str = ""
    project_id: str = ""
    slug: str = ""
    title: str = ""
    version_id: str = ""
    version_number: str = ""
    tracked: bool = False

    @property
    def display_name(self) -> str:
        return self.title or self.active_filename

    @property
    def state_text(self) -> str:
        return "已启用" if self.enabled else "已禁用"

    @property
    def version_text(self) -> str:
        return self.version_number or self.version_id or ("未知" if self.tracked else "手动安装")

    @property
    def source_label(self) -> str:
        if self.source == SOURCE_MODRINTH:
            return "Modrinth"
        if self.source == SOURCE_CURSEFORGE:
            return "CurseForge"
        return "本地"

    @property
    def size_text(self) -> str:
        return human_size(self.size_bytes)


@dataclass(frozen=True)
class UpdateCandidate:
    """An available remote update matched to a locally installed item."""

    item: InstalledItem
    source: str
    project: ContentProject
    latest_version: ContentVersion
    file: ContentFile
    plan: ContentInstallPlan
    current_version: str
    new_version: str


def _match_sidecar_entry(
    file_path: Path,
    active_filename: str,
    content_type: str,
    game_dir: Path,
    by_rel: dict[str, dict],
    by_name: dict[tuple[str, str], dict],
) -> dict | None:
    rel_key = _entry_path(game_dir, file_path).lower()
    if rel_key in by_rel:
        return by_rel[rel_key]
    active_rel = _entry_path(game_dir, file_path.with_name(active_filename)).lower()
    if active_rel in by_rel:
        return by_rel[active_rel]
    for candidate_name in (file_path.name.lower(), active_filename.lower()):
        entry = by_name.get((content_type, candidate_name))
        if entry is not None:
            return entry
    return None


def scan_installed_items(
    game_dir: Path,
    content_type: str,
    *,
    world_dir: Path | None = None,
) -> list[InstalledItem]:
    """List installed items under the folder for ``content_type`` merged with sidecar data."""
    game_root = Path(game_dir).expanduser().resolve()
    target_dir = resolve_content_dir(game_root, content_type, world_dir=world_dir)
    if _is_link_like(target_dir):
        raise ContentError(f"拒绝扫描符号链接或目录联接：{target_dir}")
    if not target_dir.is_dir():
        return []

    sidecar_entries = read_content_sidecar(game_root)
    by_rel: dict[str, dict] = {}
    by_name: dict[tuple[str, str], dict] = {}
    for entry in sidecar_entries:
        rel = str(entry.get("path") or "").strip().lower()
        if rel:
            by_rel[rel] = entry
        etype = str(entry.get("content_type") or "").strip()
        fname = str(entry.get("filename") or "").strip().lower()
        if etype and fname:
            by_name[(etype, fname)] = entry

    items: list[InstalledItem] = []
    try:
        children = list(target_dir.iterdir())
    except OSError as exc:
        raise ContentError(f"无法读取目录 {target_dir}：{exc}") from exc

    for child in children:
        if _is_link_like(child):
            continue
        try:
            info = child.lstat()
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) or not stat.S_ISREG(info.st_mode):
            continue
        if not _is_managed_filename(child.name, content_type):
            continue

        active_name, enabled = _strip_disabled_suffix(child.name)
        meta = _match_sidecar_entry(
            child, active_name, content_type, game_root, by_rel, by_name
        )
        modified = datetime.fromtimestamp(info.st_mtime, tz=timezone.utc)
        items.append(
            InstalledItem(
                path=child,
                filename=child.name,
                active_filename=active_name,
                content_type=content_type,
                enabled=enabled,
                size_bytes=int(info.st_size),
                modified=modified,
                sha1=str(meta.get("sha1") or "").strip().lower() if meta else "",
                source=str(meta.get("source") or "").strip().lower() if meta else "",
                project_id=str(meta.get("project_id") or "").strip() if meta else "",
                slug=str(meta.get("slug") or "").strip() if meta else "",
                title=str(meta.get("title") or "").strip() if meta else "",
                version_id=str(meta.get("version_id") or "").strip() if meta else "",
                version_number=str(meta.get("version_number") or "").strip() if meta else "",
                tracked=meta is not None,
            )
        )

    items.sort(key=lambda item: (0 if item.enabled else 1, item.display_name.lower(), item.filename.lower()))
    return items


def _entry_matches_item(entry: dict, old_rel: str, item: InstalledItem) -> bool:
    rel = str(entry.get("path") or "").strip().lower()
    if rel == old_rel:
        return True
    etype = str(entry.get("content_type") or "").strip()
    fname = str(entry.get("filename") or "").strip().lower()
    return etype == item.content_type and fname in (
        item.filename.lower(),
        item.active_filename.lower(),
    )


def toggle_installed_item(
    item: InstalledItem,
    *,
    game_dir: Path,
    world_dir: Path | None = None,
) -> InstalledItem:
    """Safely toggle ``.disabled`` suffix on an installed item and sync sidecar."""
    game_root = Path(game_dir).expanduser().resolve()
    target_dir = resolve_content_dir(game_root, item.content_type, world_dir=world_dir)
    _assert_managed_file(item.path, target_dir)

    if item.enabled:
        new_name = item.filename + DISABLED_SUFFIX
        new_enabled = False
    else:
        new_name, _ = _strip_disabled_suffix(item.filename)
        new_enabled = True

    dest = target_dir / new_name
    if not is_within(target_dir, dest) or dest.parent.resolve() != target_dir.resolve():
        raise ContentError("切换文件名越界，已拒绝操作。")
    if _is_link_like(dest) or dest.exists():
        raise ContentError(f"目标文件已存在或不可覆盖：{new_name}")

    old_rel = _entry_path(game_root, item.path).lower()
    try:
        os.replace(item.path, dest)
    except OSError as exc:
        raise ContentError(
            f"无法重命名 {item.filename}（如果游戏正在运行，请先关闭游戏）：\n{exc}"
        ) from exc

    entries = read_content_sidecar(game_root)
    if entries:
        new_rel = _entry_path(game_root, dest)
        updated: list[dict] = []
        changed = False
        for entry in entries:
            if _entry_matches_item(entry, old_rel, item):
                copy = dict(entry)
                copy["path"] = new_rel
                copy["filename"] = new_name
                updated.append(copy)
                changed = True
            else:
                updated.append(entry)
        if changed:
            write_content_sidecar(game_root, updated)

    return InstalledItem(
        path=dest,
        filename=new_name,
        active_filename=item.active_filename,
        content_type=item.content_type,
        enabled=new_enabled,
        size_bytes=item.size_bytes,
        modified=item.modified,
        sha1=item.sha1,
        source=item.source,
        project_id=item.project_id,
        slug=item.slug,
        title=item.title,
        version_id=item.version_id,
        version_number=item.version_number,
        tracked=item.tracked,
    )


def remove_installed_item(
    item: InstalledItem,
    *,
    game_dir: Path,
    world_dir: Path | None = None,
) -> None:
    """Safely delete an installed file inside its managed directory and clean sidecar."""
    game_root = Path(game_dir).expanduser().resolve()
    target_dir = resolve_content_dir(game_root, item.content_type, world_dir=world_dir)
    _assert_managed_file(item.path, target_dir)
    old_rel = _entry_path(game_root, item.path).lower()
    try:
        item.path.unlink()
    except OSError as exc:
        raise ContentError(
            f"无法删除 {item.filename}（如果游戏正在运行，请先关闭游戏）：\n{exc}"
        ) from exc

    entries = read_content_sidecar(game_root)
    if entries:
        filtered = [entry for entry in entries if not _entry_matches_item(entry, old_rel, item)]
        if len(filtered) != len(entries):
            write_content_sidecar(game_root, filtered)


def _fallback_project(item: InstalledItem, *, source: str) -> ContentProject:
    return ContentProject(
        id=item.project_id or item.active_filename,
        slug=item.slug or item.active_filename,
        title=item.display_name,
        description="",
        author="",
        project_type=item.content_type,
        categories=(),
        downloads=0,
        follows=0,
        date_modified=None,
        source=source,
    )


def _lookup_modrinth_hash_updates(
    source: ModrinthSource,
    hashes: list[str],
    *,
    game_version: str,
    loader: str,
) -> dict[str, ContentVersion]:
    if not hashes:
        return {}
    url = MODRINTH_API + "/version_files/update"
    matched: dict[str, ContentVersion] = {}
    for offset in range(0, len(hashes), MODRINTH_HASH_BATCH):
        chunk = hashes[offset : offset + MODRINTH_HASH_BATCH]
        body: dict[str, object] = {
            "hashes": chunk,
            "algorithm": "sha1",
        }
        if loader:
            body["loaders"] = [loader]
        if game_version:
            body["game_versions"] = [game_version]
        try:
            _status, raw = source.client.post_json(
                url,
                body,
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            )
            data = json.loads(raw)
        except (DownloadError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ContentError(f"Modrinth 哈希更新检查失败：{exc}") from exc
        if not isinstance(data, dict):
            continue
        for sha_key, raw_ver in data.items():
            parsed = _parse_modrinth_version(raw_ver)
            if parsed is not None:
                matched[str(sha_key).strip().lower()] = parsed
    return matched


def _local_sha1_map(items: Iterable[InstalledItem]) -> dict[Path, str]:
    result: dict[Path, str] = {}
    for item in items:
        if item.sha1:
            result[item.path] = item.sha1.lower()
            continue
        if item.size_bytes > MAX_HASH_LOOKUP_BYTES:
            continue
        try:
            result[item.path] = sha1_file(item.path).lower()
        except OSError:
            continue
    return result


def check_installed_updates(
    items: list[InstalledItem],
    *,
    game_dir: Path,
    content_type: str,
    game_version: str = "",
    loader: str = "",
    world_dir: Path | None = None,
    curseforge_api_key: str = "",
    modrinth_source: ModrinthSource | None = None,
    curseforge_source: CurseForgeSource | None = None,
    logger: Callable[[str], None] | None = None,
) -> tuple[list[UpdateCandidate], list[str]]:
    """Manually check for compatible updates on tracked and SHA-1-matched items."""
    if not items:
        return [], []
    game_root = Path(game_dir).expanduser().resolve()
    target_dir = resolve_content_dir(game_root, content_type, world_dir=world_dir)
    checked_world = (
        validate_world_dir(world_dir)
        if content_type == "datapack" and world_dir is not None
        else None
    )
    log = logger or (lambda _msg: None)
    eff_loader = loader if content_type in ("mod", "datapack") else ""
    if content_type == "datapack":
        eff_loader = "datapack"

    modrinth = modrinth_source or ModrinthSource(logger=log)
    cf = curseforge_source
    if cf is None and curseforge_api_key.strip():
        cf = CurseForgeSource(api_key=curseforge_api_key.strip(), logger=log)

    warnings: list[str] = []
    candidates: list[UpdateCandidate] = []
    local_hashes = _local_sha1_map(items)

    # Split into tracked-by-project vs untracked (SHA-1 lookup via Modrinth)
    untracked_items = [
        item
        for item in items
        if not item.project_id and item.path in local_hashes
    ]
    hash_to_items: dict[str, list[InstalledItem]] = {}
    for item in untracked_items:
        h = local_hashes[item.path]
        hash_to_items.setdefault(h, []).append(item)

    if hash_to_items:
        try:
            ver_map = _lookup_modrinth_hash_updates(
                modrinth,
                list(hash_to_items.keys()),
                game_version=game_version,
                loader=eff_loader,
            )
            project_ids = [ver.project_id for ver in ver_map.values() if ver.project_id]
            project_meta = {
                proj.id: proj for proj in (modrinth.projects(project_ids) if project_ids else [])
            }
            for sha_key, ver in ver_map.items():
                chosen_file = ver.primary_file
                if chosen_file is None or not chosen_file.url or not chosen_file.sha1:
                    continue
                for item in hash_to_items.get(sha_key, ()):
                    if chosen_file.sha1.lower() == local_hashes.get(item.path, ""):
                        continue
                    proj = project_meta.get(ver.project_id) or ContentProject(
                        id=ver.project_id or item.active_filename,
                        slug=item.active_filename,
                        title=item.display_name,
                        description="",
                        author="",
                        project_type=content_type,
                        categories=(),
                        downloads=0,
                        follows=0,
                        date_modified=None,
                        source=SOURCE_MODRINTH,
                    )
                    try:
                        plan = build_content_plan(
                            proj,
                            ver,
                            chosen_file,
                            game_root,
                            content_type,
                            target_dir=target_dir,
                            world_dir=checked_world,
                            overwrite=True,
                            replace_path=item.path,
                        )
                    except ContentError as exc:
                        warnings.append(f"跳过 {item.display_name}：{exc}")
                        continue
                    candidates.append(
                        UpdateCandidate(
                            item=item,
                            source=SOURCE_MODRINTH,
                            project=proj,
                            latest_version=ver,
                            file=chosen_file,
                            plan=plan,
                            current_version="SHA-1 识别",
                            new_version=ver.version_number or ver.id,
                        )
                    )
        except ContentError as exc:
            warnings.append(str(exc))

    cf_missing_key_warned = False
    for item in items:
        if not item.project_id:
            continue
        src_obj: ContentSource | None
        if item.source == SOURCE_CURSEFORGE:
            if cf is None or not cf.enabled():
                if not cf_missing_key_warned:
                    warnings.append(
                        "已忽略 CurseForge 来源的更新检查：尚未配置 CurseForge API Key。"
                    )
                    cf_missing_key_warned = True
                continue
            src_obj = cf
        else:
            src_obj = modrinth

        try:
            versions = src_obj.versions(
                item.project_id, game_version=game_version, loader=eff_loader
            )
            latest = select_best_version(
                versions, game_version=game_version, loader=eff_loader, channel="release"
            )
        except ContentError as exc:
            warnings.append(f"检查 {item.display_name} 更新失败：{exc}")
            continue
        if latest is None:
            continue
        chosen_file = latest.primary_file
        if chosen_file is None or not chosen_file.url or not chosen_file.sha1:
            warnings.append(f"跳过 {item.display_name}：最新版本缺少可用下载或 SHA-1。")
            continue
        cur_sha = local_hashes.get(item.path, item.sha1).lower()
        if chosen_file.sha1.lower() == cur_sha:
            continue
        if item.version_id and latest.id == item.version_id and not cur_sha:
            continue
        proj = _fallback_project(item, source=item.source or SOURCE_MODRINTH)
        try:
            plan = build_content_plan(
                proj,
                latest,
                chosen_file,
                game_root,
                content_type,
                target_dir=target_dir,
                world_dir=checked_world,
                overwrite=True,
                replace_path=item.path,
            )
        except ContentError as exc:
            warnings.append(f"跳过 {item.display_name}：{exc}")
            continue
        candidates.append(
            UpdateCandidate(
                item=item,
                source=proj.source,
                project=proj,
                latest_version=latest,
                file=chosen_file,
                plan=plan,
                current_version=item.version_text,
                new_version=latest.version_number or latest.id,
            )
        )

    return candidates, warnings


def format_installed_table(items: list[InstalledItem], content_type: str) -> str:
    label = content_type_label(content_type)
    if not items:
        return f"当前目录下没有已安装的{label}。"
    name_w = max(24, min(42, max(len(item.display_name) for item in items) + 2))
    ver_w = max(14, min(24, max(len(item.version_text) for item in items) + 2))
    lines = [
        f"{'名称':<{name_w}}{'状态':<8}{'版本':<{ver_w}}{'来源':<12}{'大小':>10}  文件名"
    ]
    for item in items:
        lines.append(
            f"{item.display_name[:name_w - 1]:<{name_w}}{item.state_text:<8}"
            f"{item.version_text[:ver_w - 1]:<{ver_w}}{item.source_label:<12}"
            f"{item.size_text:>10}  {item.filename}"
        )
    lines.append(f"共 {len(items)} 项{label}。")
    return "\n".join(lines)


def format_update_table(candidates: list[UpdateCandidate]) -> str:
    if not candidates:
        return "所有已追踪及可识别的内容均已是最新兼容版本。"
    name_w = max(22, min(38, max(len(c.item.display_name) for c in candidates) + 2))
    lines = [f"{'名称':<{name_w}}{'当前版本':<18}{'可用更新':<18}{'大小':>10}  新文件名"]
    for c in candidates:
        lines.append(
            f"{c.item.display_name[:name_w - 1]:<{name_w}}"
            f"{c.current_version[:17]:<18}{c.new_version[:17]:<18}"
            f"{human_size(c.file.size):>10}  {c.plan.filename}"
        )
    lines.append(f"共发现 {len(candidates)} 项可更新内容。")
    return "\n".join(lines)
