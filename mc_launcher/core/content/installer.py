"""Content target validation, sidecar tracking, and single-file install."""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..net import CONTENT_HOSTS, DownloadSpec, HttpClient, PauseToken, sha1_file
from ..safety import is_within
from .models import (
    CONTENT_TYPES,
    SIDECAR_NAME,
    SIDECAR_SCHEMA,
    ContentError,
    ContentFile,
    ContentInstallOutcome,
    ContentInstallPlan,
    ContentProject,
    ContentVersion,
    WorldInfo,
    _validate_content_url,
    sanitize_content_filename,
    select_best_version,
)
from .sources import ContentSource, get_content_source

def default_target_dir(
    game_root: Path, content_type: str, world_dir: Path | None = None
) -> Path:
    game_root = Path(game_root)
    if content_type == "mod":
        return game_root / "mods"
    if content_type == "resourcepack":
        return game_root / "resourcepacks"
    if content_type == "shader":
        return game_root / "shaderpacks"
    if content_type == "datapack":
        if world_dir is None:
            raise ContentError("安装数据包前必须选择世界文件夹（包含 level.dat）。")
        return Path(world_dir) / "datapacks"
    if content_type == "modpack":
        return game_root / "modpacks"
    raise ContentError(f"未知内容类型：{content_type}")


def list_worlds(game_root: Path) -> list[WorldInfo]:
    saves = Path(game_root) / "saves"
    result: list[WorldInfo] = []
    if not saves.is_dir():
        return result
    try:
        for item in saves.iterdir():
            try:
                if item.is_dir() and (item / "level.dat").is_file():
                    result.append(WorldInfo(path=item, name=item.name))
            except OSError:
                continue
    except OSError:
        return result
    result.sort(key=lambda item: item.name.lower())
    return result


def validate_world_dir(world_dir: Path) -> Path:
    world = Path(world_dir).expanduser()
    try:
        world = world.resolve()
    except OSError as exc:
        raise ContentError(f"世界目录无效：{world_dir}") from exc
    if not world.is_dir():
        raise ContentError(f"世界目录不存在：{world}")
    if not (world / "level.dat").is_file():
        raise ContentError(
            f"这不是 Minecraft 世界文件夹（缺少 level.dat）：{world}"
        )
    return world


def _validate_target_root(target: Path, game_root: Path, content_type: str, world_dir: Path | None) -> Path:
    target = Path(target).expanduser()
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise ContentError(f"目标目录无效：{target}") from exc
    if resolved.parent == resolved:
        raise ContentError("拒绝把内容安装到磁盘根目录。")
    windows_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    if is_within(windows_dir, resolved):
        raise ContentError(f"拒绝把内容安装到 Windows 系统目录：{resolved}")
    allowed_roots: list[Path] = [Path(game_root).resolve()]
    if content_type == "datapack" and world_dir is not None:
        allowed_roots.append(Path(world_dir).resolve())
    if not any(is_within(root, resolved) for root in allowed_roots):
        raise ContentError(
            f"目标目录必须位于游戏目录（或所选世界目录）内：{resolved}"
        )
    return resolved


def _validate_replace_path(replace_path: Path, target_dir: Path) -> Path:
    candidate = Path(replace_path).expanduser()
    try:
        if candidate.is_symlink() or (
            hasattr(os.path, "isjunction") and os.path.isjunction(candidate)  # type: ignore[attr-defined]
        ):
            raise ContentError(f"拒绝替换符号链接或目录联接：{candidate}")
        resolved = candidate.resolve()
        target_resolved = Path(target_dir).resolve()
    except OSError as exc:
        raise ContentError(f"被替换文件路径无效：{replace_path}") from exc
    if not is_within(target_resolved, resolved) or resolved.parent != target_resolved:
        raise ContentError(f"被替换文件必须位于目标目录内：{candidate}")
    return resolved


def build_content_plan(
    project: ContentProject,
    version: ContentVersion,
    file: ContentFile | None,
    game_root: Path,
    content_type: str,
    *,
    target_dir: Path | None = None,
    world_dir: Path | None = None,
    overwrite: bool = False,
    replace_path: Path | None = None,
) -> ContentInstallPlan:
    """Validate everything about one file before it is downloaded."""
    if content_type not in CONTENT_TYPES:
        raise ContentError(f"未知内容类型：{content_type}")
    if project.id and version.project_id and project.id != version.project_id:
        raise ContentError("项目与版本不匹配，已拒绝安装。")
    file = file or version.primary_file
    if file is None:
        raise ContentError("该版本没有可下载的文件。")
    filename = sanitize_content_filename(file.filename, content_type)
    if not file.url:
        raise ContentError(
            "该文件没有可用的下载地址（CurseForge 作者可能禁止第三方分发）。\n"
            f"请打开项目页面手动下载：{project.page_url or '(无链接)'}"
        )
    _validate_content_url(file.url)
    if not file.sha1:
        raise ContentError(
            "文件缺少 SHA-1，已拒绝自动下载。\n"
            "这通常意味着来源元数据不完整；请改用其他来源或手动下载。"
        )
    game_root = Path(game_root).resolve()
    if target_dir is None:
        target = default_target_dir(game_root, content_type, world_dir)
    else:
        target = Path(target_dir)
    target = _validate_target_root(target, game_root, content_type, world_dir)
    dest = target / filename
    if not is_within(target, dest):
        raise ContentError("目标文件路径越界，已拒绝安装。")
    if len(str(dest)) > 250:
        raise ContentError("目标路径过长，请缩短游戏目录或文件名。")
    checked_replace = (
        _validate_replace_path(replace_path, target) if replace_path is not None else None
    )
    return ContentInstallPlan(
        project=project,
        version=version,
        file=file,
        content_type=content_type,
        game_root=game_root,
        target_dir=target,
        dest=dest,
        overwrite=bool(overwrite),
        replace_path=checked_replace,
    )


def build_content_plan_for_version(
    project: ContentProject,
    content_type: str,
    game_root: Path,
    *,
    game_version: str = "",
    loader: str = "",
    channel: str = "release",
    version_id: str = "",
    target_dir: Path | None = None,
    world_dir: Path | None = None,
    overwrite: bool = False,
    source: ContentSource | None = None,
) -> ContentInstallPlan:
    """Fetch versions, select one (or ``version_id``) and build a plan."""
    src = source or get_content_source(project.source)
    versions = src.versions(
        project.id, game_version=game_version, loader=loader
    )
    version: ContentVersion | None = None
    if version_id:
        version = next((item for item in versions if item.id == version_id), None)
        if version is None:
            raise ContentError(f"版本 {version_id} 不在 {project.title} 的版本列表中。")
    else:
        version = select_best_version(
            versions, game_version=game_version, loader=loader, channel=channel
        )
    if version is None:
        raise ContentError(
            f"{project.title} 没有匹配的版本"
            f"（游戏 {game_version or '全部'} / 加载器 {loader or '全部'}）。"
        )
    return build_content_plan(
        project,
        version,
        version.primary_file,
        game_root,
        content_type,
        target_dir=target_dir,
        world_dir=world_dir,
        overwrite=overwrite,
    )


# ---------------------------------------------------------------------------
# Sidecar (installed content index)
# ---------------------------------------------------------------------------


def content_sidecar_path(game_root: Path) -> Path:
    return Path(game_root) / SIDECAR_NAME


def _entry_path(game_root: Path, dest: Path) -> str:
    root = Path(game_root).resolve()
    target = Path(dest).resolve()
    try:
        return target.relative_to(root).as_posix()
    except ValueError:
        return target.as_posix()


def read_content_sidecar(game_root: Path) -> list[dict[str, Any]]:
    path = content_sidecar_path(game_root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict) or data.get("schema") != SIDECAR_SCHEMA:
        return []
    entries = data.get("entries")
    if not isinstance(entries, list):
        return []
    result = []
    for item in entries:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            result.append(item)
    return result


def write_content_sidecar(game_root: Path, entries: list[dict[str, Any]]) -> Path:
    """Atomically persist ``.mc-launcher-content.json`` entries."""
    path = content_sidecar_path(game_root)
    payload = {"schema": SIDECAR_SCHEMA, "entries": entries[-2000:]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary, path)
    except OSError as exc:
        raise ContentError(f"无法写入已安装内容记录：{exc}") from exc
    return path


def record_content_install(plan: ContentInstallPlan) -> Path:
    """Record an installed file without discarding unrelated entries."""
    entries = read_content_sidecar(plan.game_root)
    key = _entry_path(plan.game_root, plan.dest)
    drop_keys = {key}
    if plan.replace_path is not None:
        drop_keys.add(_entry_path(plan.game_root, plan.replace_path))
    entry = {
        "content_type": plan.content_type,
        "project_id": plan.project.id,
        "slug": plan.project.slug,
        "title": plan.project.title,
        "version_id": plan.version.id,
        "version_number": plan.version.version_number,
        "filename": plan.dest.name,
        "path": key,
        "sha1": plan.file.sha1,
        "size": plan.file.size,
        "source": plan.project.source,
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    entries = [item for item in entries if item.get("path") not in drop_keys]
    entries.append(entry)
    return write_content_sidecar(plan.game_root, entries)


def is_content_installed(game_root: Path, dest: Path) -> bool:
    key = _entry_path(game_root, dest)
    return any(item.get("path") == key for item in read_content_sidecar(game_root))


# ---------------------------------------------------------------------------
# Single-file installation
# ---------------------------------------------------------------------------


def _default_client(logger: Callable[[str], None] | None = None) -> HttpClient:
    return HttpClient(
        CONTENT_HOSTS,
        strict_redirects=False,
        timeout=30.0,
        retries=1,
        logger=logger,
    )


def _file_matches(path: Path, sha1: str, size: int = 0) -> bool:
    try:
        if size and path.stat().st_size != size:
            return False
        return bool(sha1) and sha1_file(path).lower() == sha1.lower()
    except OSError:
        return False


def install_content(
    plan: ContentInstallPlan,
    *,
    client: HttpClient | None = None,
    progress: Callable[[int], None] | None = None,
    cancel: threading.Event | None = None,
    pause: PauseToken | None = None,
    confirmed: bool = False,
    logger: Callable[[str], None] | None = None,
) -> ContentInstallOutcome:
    """Download one content file after explicit confirmation."""
    if not confirmed:
        raise ContentError(
            "尚未确认下载。请点击“下载并安装”并在确认对话框中选择继续。"
        )
    log = logger or (lambda _message: None)
    replace_target = (
        _validate_replace_path(plan.replace_path, plan.target_dir)
        if plan.replace_path is not None
        else None
    )

    def _cleanup_replaced() -> None:
        if replace_target is None:
            return
        try:
            if replace_target.resolve() != plan.dest.resolve() and replace_target.exists():
                replace_target.unlink()
        except OSError as exc:
            log(f"警告：旧版本文件清理失败 {replace_target.name}：{exc}")

    if plan.dest.exists() and not plan.overwrite:
        if _file_matches(plan.dest, plan.file.sha1, plan.file.size):
            _cleanup_replaced()
            record_content_install(plan)
            return ContentInstallOutcome(
                plan=plan, already_installed=True, sidecar=content_sidecar_path(plan.game_root)
            )
        raise ContentError(
            f"目标文件已存在且内容不同：\n{plan.dest}\n"
            "请确认是否覆盖，或先备份原文件。"
        )
    http = client or _default_client(log)
    # Re-check with the actual client's own host policy.
    http.validate_initial(plan.file.url)
    try:
        plan.target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ContentError(f"无法创建目标目录：{plan.target_dir}\n{exc}") from exc
    spec = DownloadSpec(
        dest=plan.dest,
        url=plan.file.url,
        sha1=plan.file.sha1,
        size=plan.file.size or None,
        label=f"{plan.project.title} / {plan.dest.name}",
    )
    downloaded = http.download_file(
        spec, progress=progress, cancel=cancel, pause=pause
    )
    _cleanup_replaced()
    record_content_install(plan)
    return ContentInstallOutcome(
        plan=plan,
        downloaded_bytes=downloaded,
        sidecar=content_sidecar_path(plan.game_root),
    )


