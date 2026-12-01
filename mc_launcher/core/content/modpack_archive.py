"""ZIP safety validation, modpack archive parsing, and modpack installation."""

from __future__ import annotations

import json
import re
import stat
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from ..errors import VersionError
from ..net import (
    CancelledError,
    DownloadError,
    DownloadSpec,
    HttpClient,
    PauseToken,
    human_size,
)
from ..safety import is_within, safe_component
from ..storage import cache_dir
from .curseforge import CurseForgeSource
from .installer import _default_client, _file_matches
from .models import (
    CURSEFORGE_MANUAL_LIST_NAME,
    MAX_CONTENT_FILE_BYTES,
    MAX_MRPACK_FILES,
    MAX_MRPACK_INDEX_BYTES,
    MAX_ZIP_ENTRIES,
    MAX_ZIP_FILE_BYTES,
    MAX_ZIP_TOTAL_BYTES,
    MODPACK_FORMAT_CURSEFORGE,
    MODPACK_FORMAT_MODRINTH,
    MODPACK_MARKER_NAME,
    MODPACK_MARKER_SCHEMA,
    ContentError,
    ContentFile,
    ContentProgress,
    ContentProject,
    ContentSearchResult,
    ContentVersion,
    CurseForgeManifestFile,
    ModpackFile,
    ModpackIndex,
    ModpackOutcome,
    ModpackPlan,
    _optional_int,
    _optional_text,
    _safe_rel,
    _sha1_or_empty,
    _sha512_or_empty,
    _validate_content_url,
    sanitize_content_filename,
)

# ---------------------------------------------------------------------------
# ZIP safety and .mrpack
# ---------------------------------------------------------------------------


def _zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def validate_zip_archive(
    path: Path,
    *,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_file_bytes: int = MAX_ZIP_FILE_BYTES,
) -> list[zipfile.ZipInfo]:
    """Validate every entry before any byte is extracted."""
    path = Path(path)
    if not path.is_file():
        raise ContentError(f"压缩包不存在：{path}")
    if not zipfile.is_zipfile(path):
        raise ContentError(f"不是有效的 ZIP / .mrpack 文件：{path.name}")
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > max_entries:
                raise ContentError(
                    f"压缩包条目过多（{len(infos)} > {max_entries}），已拒绝。"
                )
            total = 0
            for info in infos:
                name = info.filename
                if "\x00" in name:
                    raise ContentError("压缩包条目包含空字符。")
                if info.flag_bits & 0x1:
                    raise ContentError(f"压缩包条目被加密，已拒绝：{name}")
                if _zip_symlink(info):
                    raise ContentError(f"压缩包包含符号链接，已拒绝：{name}")
                normalized = name[:-1] if name.endswith("/") else name
                if not normalized:
                    continue
                _safe_rel(normalized, what="压缩包条目")
                if info.file_size > max_file_bytes:
                    raise ContentError(
                        f"压缩包内单个文件过大：{name}"
                        f"（{human_size(info.file_size)}）"
                    )
                total += max(0, info.file_size)
                if total > max_total_bytes:
                    raise ContentError(
                        f"压缩包解压后总大小超过限制（{human_size(max_total_bytes)}）。"
                    )
            return infos
    except zipfile.BadZipFile as exc:
        raise ContentError(f"压缩包已损坏：{path.name}") from exc
    except OSError as exc:
        raise ContentError(f"无法读取压缩包：{path.name}\n{exc}") from exc


def extract_zip_prefix(
    archive_path: Path,
    dest_root: Path,
    prefix: str,
    *,
    overwrite: bool = False,
    max_file_bytes: int = MAX_ZIP_FILE_BYTES,
) -> int:
    """Extract entries below ``prefix`` into ``dest_root`` safely.

    Returns the number of files written.  Paths are re-validated both before
    and after joining, so a malicious entry cannot escape ``dest_root``.
    """
    dest_root = Path(dest_root).resolve()
    prefix = prefix.replace("\\", "/").strip("/")
    written = 0
    try:
        with zipfile.ZipFile(archive_path) as archive:
            for info in archive.infolist():
                name = info.filename
                if info.is_dir():
                    continue
                if prefix:
                    if not name.startswith(prefix + "/"):
                        continue
                    relative = name[len(prefix) + 1 :]
                else:
                    relative = name
                if not relative:
                    continue
                rel_path = _safe_rel(relative, what="整合包覆盖文件")
                target = dest_root / rel_path
                if not is_within(dest_root, target):
                    raise ContentError(f"整合包覆盖文件越界：{name}")
                if target.exists() and not overwrite:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open("wb") as output:
                    remaining = max_file_bytes
                    while True:
                        chunk = source.read(256 * 1024)
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise ContentError(
                                f"整合包覆盖文件超过大小限制：{name}"
                            )
                        output.write(chunk)
                written += 1
    except zipfile.BadZipFile as exc:
        raise ContentError(f"整合包已损坏：{archive_path.name}") from exc
    except OSError as exc:
        raise ContentError(f"解压整合包失败：{exc}") from exc
    return written


def _parse_curseforge_loader(loader_id: str) -> tuple[str, str]:
    clean = loader_id.strip()
    lower = clean.lower()
    for prefix, dep_key in (
        ("forge-", "forge"),
        ("fabric-", "fabric-loader"),
        ("neoforge-", "neoforge"),
        ("quilt-", "quilt-loader"),
    ):
        if lower.startswith(prefix):
            version = clean[len(prefix) :].strip()
            if version:
                return dep_key, version
    return "unknown-loader", clean


def _read_modrinth_index_from_zip(
    archive_path: Path,
    infos: list[zipfile.ZipInfo],
    index_info: zipfile.ZipInfo,
) -> ModpackIndex:
    if index_info.file_size > MAX_MRPACK_INDEX_BYTES:
        raise ContentError("整合包索引文件过大，已拒绝。")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            payload = archive.read(index_info)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ContentError(f"无法读取整合包索引：{exc}") from exc
    try:
        data = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContentError(f"整合包索引不是有效 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ContentError("整合包索引根节点不是对象。")
    format_version = _optional_int(data.get("formatVersion"), default=1)
    if format_version != 1:
        raise ContentError(f"不支持的整合包格式版本：{format_version}")
    name = _optional_text(data.get("name"), maximum=200) or archive_path.stem
    version_id = _optional_text(data.get("versionId"), maximum=120) or "1"
    raw_dependencies = data.get("dependencies")
    dependencies: dict[str, str] = {}
    if isinstance(raw_dependencies, dict):
        for key, value in raw_dependencies.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            if len(key) > 60 or len(value) > 120:
                continue
            dependencies[key] = value
    raw_files = data.get("files")
    if not isinstance(raw_files, list):
        raise ContentError("整合包索引缺少 files 列表。")
    if len(raw_files) > MAX_MRPACK_FILES:
        raise ContentError("整合包文件数量过多，已拒绝。")
    files: list[ModpackFile] = []
    for raw in raw_files:
        if not isinstance(raw, dict):
            continue
        rel = _safe_rel(raw.get("path"), what="整合包文件路径")
        if rel.parts and rel.parts[0] in ("overrides", "client-overrides"):
            raise ContentError(f"整合包文件路径不能位于 overrides 下：{rel}")
        hashes = raw.get("hashes") if isinstance(raw.get("hashes"), dict) else {}
        sha1 = _sha1_or_empty(hashes.get("sha1"))
        if not sha1:
            raise ContentError(
                f"整合包文件缺少 SHA-1，已拒绝自动下载：{rel}"
            )
        downloads = raw.get("downloads")
        urls: list[str] = []
        if isinstance(downloads, list):
            for item in downloads[:5]:
                if not isinstance(item, str) or not item:
                    continue
                try:
                    urls.append(_validate_content_url(item, what="整合包文件地址"))
                except ContentError:
                    continue
        if not urls:
            raise ContentError(f"整合包文件没有可用的下载地址：{rel}")
        env = raw.get("env") if isinstance(raw.get("env"), dict) else {}
        files.append(
            ModpackFile(
                path=rel,
                urls=tuple(urls),
                sha1=sha1,
                sha512=_sha512_or_empty(hashes.get("sha512")),
                size=_optional_int(
                    raw.get("fileSize"), maximum=MAX_CONTENT_FILE_BYTES
                ),
                env_client=_optional_text(env.get("client"), maximum=16) or "required",
                env_server=_optional_text(env.get("server"), maximum=16) or "required",
            )
        )
    has_overrides = any(
        info.filename.startswith("overrides/") for info in infos if not info.is_dir()
    )
    has_client_overrides = any(
        info.filename.startswith("client-overrides/")
        for info in infos
        if not info.is_dir()
    )
    return ModpackIndex(
        archive=archive_path,
        format_version=format_version,
        name=name,
        version_id=version_id,
        dependencies=dependencies,
        files=files,
        has_overrides=has_overrides,
        has_client_overrides=has_client_overrides,
        format=MODPACK_FORMAT_MODRINTH,
        overrides_dir="overrides",
    )


def _read_curseforge_manifest_from_zip(
    archive_path: Path,
    infos: list[zipfile.ZipInfo],
    manifest_info: zipfile.ZipInfo,
) -> ModpackIndex:
    if manifest_info.file_size > MAX_MRPACK_INDEX_BYTES:
        raise ContentError("CurseForge manifest.json 过大，已拒绝。")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            payload = archive.read(manifest_info)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ContentError(f"无法读取 manifest.json：{exc}") from exc
    try:
        data = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContentError(f"manifest.json 不是有效 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ContentError("manifest.json 根节点不是对象。")
    manifest_type = _optional_text(data.get("manifestType"), maximum=60)
    if manifest_type and manifest_type != "minecraftModpack":
        raise ContentError(f"不支持的 CurseForge 清单类型：{manifest_type}")
    manifest_version = _optional_int(data.get("manifestVersion"), default=1)
    if manifest_version != 1:
        raise ContentError(f"不支持的 CurseForge 清单版本：{manifest_version}")
    mc_block = data.get("minecraft")
    if not isinstance(mc_block, dict):
        raise ContentError("manifest.json 缺少 minecraft 字段。")
    mc_version = _optional_text(mc_block.get("version"), maximum=120)
    if not mc_version:
        raise ContentError("manifest.json 缺少 minecraft.version。")

    dependencies: dict[str, str] = {"minecraft": mc_version}
    raw_loaders = mc_block.get("modLoaders")
    if isinstance(raw_loaders, list) and raw_loaders:
        chosen_id = ""
        for item in raw_loaders:
            if isinstance(item, dict) and item.get("primary"):
                candidate = _optional_text(item.get("id"), maximum=120)
                if candidate:
                    chosen_id = candidate
                    break
        if not chosen_id:
            for item in raw_loaders:
                if isinstance(item, dict):
                    candidate = _optional_text(item.get("id"), maximum=120)
                    if candidate:
                        chosen_id = candidate
                        break
        if chosen_id:
            dep_key, dep_val = _parse_curseforge_loader(chosen_id)
            dependencies[dep_key] = dep_val

    raw_overrides = data.get("overrides")
    if raw_overrides is None or (isinstance(raw_overrides, str) and not raw_overrides.strip()):
        overrides_dir = "overrides"
    elif isinstance(raw_overrides, str):
        overrides_dir = _safe_rel(raw_overrides.strip("/\\"), what="整合包覆盖目录").as_posix()
    else:
        raise ContentError("manifest.json 中的 overrides 字段无效。")

    raw_files = data.get("files")
    if raw_files is None:
        raw_files = []
    if not isinstance(raw_files, list):
        raise ContentError("manifest.json 中的 files 字段不是列表。")
    if len(raw_files) > MAX_MRPACK_FILES:
        raise ContentError("整合包文件数量过多，已拒绝。")
    cf_files: list[CurseForgeManifestFile] = []
    for raw in raw_files:
        if not isinstance(raw, dict):
            continue
        project_id = _optional_int(raw.get("projectID"), default=0, maximum=2**63 - 1)
        file_id = _optional_int(raw.get("fileID"), default=0, maximum=2**63 - 1)
        if project_id <= 0 or file_id <= 0:
            raise ContentError("manifest.json 包含无效的 projectID 或 fileID。")
        cf_files.append(
            CurseForgeManifestFile(
                project_id=project_id,
                file_id=file_id,
                required=bool(raw.get("required", True)),
            )
        )

    name = _optional_text(data.get("name"), maximum=200) or archive_path.stem
    version_id = _optional_text(data.get("version"), maximum=120) or "1"
    prefix = overrides_dir + "/"
    has_overrides = any(
        info.filename.startswith(prefix) for info in infos if not info.is_dir()
    )
    return ModpackIndex(
        archive=archive_path,
        format_version=manifest_version,
        name=name,
        version_id=version_id,
        dependencies=dependencies,
        files=[],
        has_overrides=has_overrides,
        has_client_overrides=False,
        format=MODPACK_FORMAT_CURSEFORGE,
        overrides_dir=overrides_dir,
        curseforge_files=cf_files,
    )


def read_curseforge_manifest(archive_path: Path) -> ModpackIndex:
    """Parse and validate CurseForge ``manifest.json`` from a local ZIP."""
    archive_path = Path(archive_path)
    infos = validate_zip_archive(archive_path)
    names = {info.filename: info for info in infos}
    manifest_info = names.get("manifest.json")
    if manifest_info is None:
        raise ContentError("不是 CurseForge 整合包：缺少 manifest.json。")
    return _read_curseforge_manifest_from_zip(archive_path, infos, manifest_info)


def read_modpack_archive(archive_path: Path) -> ModpackIndex:
    """Parse a Modrinth (``.mrpack``) or CurseForge (``manifest.json``) archive."""
    archive_path = Path(archive_path)
    infos = validate_zip_archive(archive_path)
    names = {info.filename: info for info in infos}
    mr_info = names.get("modrinth.index.json")
    if mr_info is not None:
        return _read_modrinth_index_from_zip(archive_path, infos, mr_info)
    cf_info = names.get("manifest.json")
    if cf_info is not None:
        return _read_curseforge_manifest_from_zip(archive_path, infos, cf_info)
    raise ContentError(
        "不是受支持的整合包：缺少 modrinth.index.json（Modrinth）或 manifest.json（CurseForge）。"
    )


def read_mrpack(archive_path: Path) -> ModpackIndex:
    """Parse a supported modpack archive (Modrinth ``.mrpack`` or CurseForge ZIP)."""
    return read_modpack_archive(archive_path)


def content_instance_name(slug: str, version_id: str) -> str:
    """Return a filesystem-safe instance name.

    Chinese pack names are common on Modrinth, so Unicode letters are kept;
    only separators, control characters and other Windows-invalid characters
    are collapsed to ``-``.
    """
    safe_base = re.sub(
        r"[^\w.-]+", "-", (slug or "").strip(), flags=re.UNICODE
    ).strip(".-")[:48] or "modpack"
    safe_version = re.sub(
        r"[^\w.-]+", "-", (version_id or "").strip(), flags=re.UNICODE
    ).strip(".-")[:40] or "1"
    return f"{safe_base}-{safe_version}"


def build_modpack_instance_name(index: ModpackIndex, slug: str = "") -> str:
    base = (slug or "").strip() or "modpack"
    return content_instance_name(base, index.version_id)


def build_modpack_plan(
    index: ModpackIndex,
    game_root: Path,
    *,
    slug: str = "",
    overwrite: bool = False,
    instance_dir: Path | None = None,
    version_dir: Path | None = None,
    version_id: str = "",
    launchable: bool = False,
    loader_label: str = "",
) -> ModpackPlan:
    game_root = Path(game_root).resolve()
    name = build_modpack_instance_name(index, slug)
    try:
        safe_name = safe_component(name, what="整合包实例名", max_length=120)
    except VersionError as exc:
        raise ContentError(str(exc)) from exc
    if instance_dir is None:
        instance_dir = game_root / "modpacks" / safe_name
    instance_dir = Path(instance_dir).resolve()
    if not is_within(game_root, instance_dir):
        raise ContentError("整合包实例目录越界，已拒绝。")
    if len(str(instance_dir)) > 230:
        raise ContentError("整合包实例路径过长，请缩短游戏目录。")
    if version_dir is not None:
        version_dir = Path(version_dir).resolve()
        if not is_within(game_root / "versions", version_dir):
            raise ContentError("整合包版本目录越界，已拒绝。")
    return ModpackPlan(
        index=index,
        game_root=game_root,
        instance_dir=instance_dir,
        overwrite=bool(overwrite),
        version_dir=version_dir,
        version_id=version_id or (safe_name if version_dir is not None else ""),
        launchable=bool(launchable),
        loader_label=loader_label,
    )


def _marker_path(instance_dir: Path) -> Path:
    return Path(instance_dir) / MODPACK_MARKER_NAME


def read_modpack_marker(instance_dir: Path) -> dict[str, Any] | None:
    path = _marker_path(instance_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def write_modpack_marker(plan: ModpackPlan, outcome: ModpackOutcome) -> None:
    """Write the instance marker after content (and optionally version) install."""
    index = plan.index
    marker_payload = {
        "schema": MODPACK_MARKER_SCHEMA,
        "format": index.format,
        "name": index.name,
        "version_id": index.version_id,
        "dependencies": index.dependencies,
        "archive": str(index.archive),
        "files": [
            {
                "path": item.path.as_posix(),
                "sha1": item.sha1,
                "size": item.size,
            }
            for item in index.files
        ],
        "curseforge_file_count": len(index.curseforge_files),
        "manual_files": len(outcome.manual_files),
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "complete": outcome.complete,
        "launchable": bool(plan.launchable and outcome.complete),
        "game_dir": str(plan.instance_dir),
        "loader": plan.loader_label,
        "instance_version_id": plan.version_id,
        "version_dir": str(plan.version_dir) if plan.version_dir is not None else "",
    }
    try:
        _marker_path(plan.instance_dir).write_text(
            json.dumps(marker_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        outcome.warnings.append(f"无法写入整合包安装记录：{exc}")


def _write_curseforge_manual_list(
    instance_dir: Path,
    index: ModpackIndex,
    notes: Sequence[str],
    *,
    missing_key: bool = False,
) -> Path | None:
    path = instance_dir / CURSEFORGE_MANUAL_LIST_NAME
    if not notes:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    header = [
        f"# CurseForge 整合包手动下载清单：{index.name} {index.version_id}",
        f"# 实例目录：{instance_dir}",
        (
            "# 原因：当前未配置 CurseForge API Key。配置 Key 后再次安装该压缩包可自动补齐，"
            "或打开下方链接手动下载 .jar 放入实例 mods/ 目录。"
            if missing_key
            else "# 原因：以下条目由作者禁止第三方自动下载、缺少 SHA-1 或未在 CurseForge API 返回，"
            "请打开链接手动下载并放入实例 mods/（资源包放入 resourcepacks/）目录。"
        ),
        "",
    ]
    path.write_text("\n".join(header + list(notes)) + "\n", encoding="utf-8")
    return path


def install_modpack(
    plan: ModpackPlan,
    *,
    client: HttpClient | None = None,
    progress: Callable[[ContentProgress], None] | None = None,
    cancel: threading.Event | None = None,
    pause: PauseToken | None = None,
    confirmed: bool = False,
    logger: Callable[[str], None] | None = None,
    write_marker: bool = True,
    curseforge_source: CurseForgeSource | None = None,
    curseforge_api_key: str = "",
) -> ModpackOutcome:
    """Install a parsed modpack (``.mrpack`` or CurseForge ZIP) into an instance.

    The low-level installer only writes overrides/files and the marker.  A
    launchable instance is orchestrated by :mod:`mc_launcher.core.modpack`,
    which installs the game + loader first and writes the version JSON after
    this function succeeds (``write_marker=False`` then a final marker write).
    """
    if not confirmed:
        raise ContentError("尚未确认安装整合包。")
    log = logger or (lambda _message: None)
    http = client or _default_client(log)
    index = plan.index
    instance_dir = plan.instance_dir
    marker = read_modpack_marker(instance_dir)
    if instance_dir.exists() and any(instance_dir.iterdir()) and not plan.overwrite:
        if marker is None:
            raise ContentError(
                f"实例目录已存在且非本启动器创建：\n{instance_dir}\n"
                "请选择覆盖或删除该目录后重试。"
            )

    outcome = ModpackOutcome(
        archive=index.archive,
        instance_dir=instance_dir,
        index=index,
        version_dir=plan.version_dir,
        version_id=plan.version_id,
        launchable=plan.launchable,
        loader_label=plan.loader_label,
    )
    try:
        instance_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ContentError(f"无法创建整合包实例目录：{instance_dir}\n{exc}") from exc

    files_to_install: list[ModpackFile] = list(index.files)
    manual_notes: list[str] = []
    missing_cf_key = False
    if index.format == MODPACK_FORMAT_CURSEFORGE and index.curseforge_files:
        cf_source = curseforge_source
        if cf_source is None and curseforge_api_key.strip():
            cf_source = CurseForgeSource(
                api_key=curseforge_api_key.strip(),
                client=http,
                logger=log,
            )
        if cf_source is not None and cf_source.enabled():
            log(
                f"正在通过 CurseForge API 解析 {len(index.curseforge_files)} 个整合包文件…"
            )
            resolved_cf, manual_notes = cf_source.resolve_manifest_files(
                index.curseforge_files
            )
            files_to_install.extend(resolved_cf)
            if manual_notes:
                outcome.warnings.append(
                    f"有 {len(manual_notes)} 个 CurseForge 条目无法自动下载（详见 {CURSEFORGE_MANUAL_LIST_NAME}）。"
                )
        else:
            missing_cf_key = True
            manual_notes = [
                f"projectID={entry.project_id} fileID={entry.file_id}"
                f"（{'必需' if entry.required else '可选'}） | {entry.manual_url}"
                for entry in index.curseforge_files
            ]
            outcome.warnings.append(
                f"未配置 CurseForge API Key，已跳过自动解析 {len(manual_notes)} 个模组条目，"
                f"手动下载清单已写入 {CURSEFORGE_MANUAL_LIST_NAME}。"
            )
            log(outcome.warnings[-1])

    outcome.manual_files = list(manual_notes)
    try:
        _write_curseforge_manual_list(
            instance_dir, index, manual_notes, missing_key=missing_cf_key
        )
    except OSError as exc:
        outcome.warnings.append(f"无法写入手动下载清单：{exc}")

    total_bytes = sum(item.size or 0 for item in files_to_install if item.client_supported)
    state = ContentProgress(
        phase="安装整合包",
        total=total_bytes,
        files_total=len([item for item in files_to_install if item.client_supported]),
    )
    last_emit = 0.0

    def emit(force: bool = False) -> None:
        nonlocal last_emit
        if progress is None:
            return
        now = time.monotonic()
        if not force and now - last_emit < 0.1:
            return
        last_emit = now
        try:
            progress(
                ContentProgress(
                    phase=state.phase,
                    current=state.current,
                    downloaded=state.downloaded,
                    total=state.total,
                    files_done=state.files_done,
                    files_total=state.files_total,
                )
            )
        except Exception:
            pass

    emit(force=True)
    overrides_prefix = index.overrides_dir or "overrides"
    for prefix, enabled in (
        (overrides_prefix, index.has_overrides),
        ("client-overrides", index.has_client_overrides),
    ):
        if not enabled:
            continue
        state.phase = "解压覆盖文件"
        state.current = prefix
        emit(force=True)
        written = extract_zip_prefix(
            index.archive,
            instance_dir,
            prefix,
            overwrite=plan.overwrite,
        )
        if written:
            outcome.warnings.append(f"已解压 {prefix}/：{written} 个文件")

    failures: list[str] = []
    downloaded_paths: list[Path] = []
    completed_bytes = 0
    for item in files_to_install:
        if cancel is not None and cancel.is_set():
            raise CancelledError("安装已取消。")
        if not item.client_supported:
            outcome.skipped_files += 1
            outcome.warnings.append(
                f"跳过客户端不支持的文件（env.client={item.env_client}）：{item.path}"
            )
            continue
        state.phase = "下载整合包文件"
        state.current = item.path.as_posix()
        state.downloaded = completed_bytes
        emit(force=True)
        dest = instance_dir / item.path
        if not is_within(instance_dir, dest):
            failures.append(f"{item.path}：路径越界")
            continue
        if dest.is_file() and _file_matches(dest, item.sha1, item.size):
            outcome.skipped_files += 1
            state.files_done += 1
            completed_bytes += item.size or 0
            state.downloaded = completed_bytes
            continue
        if dest.exists() and not plan.overwrite:
            failures.append(f"{item.path}：目标已存在且未确认覆盖")
            continue
        spec = DownloadSpec(
            dest=dest,
            url=item.urls[0],
            fallback_urls=tuple(item.urls[1:]),
            sha1=item.sha1,
            size=item.size or None,
            label=item.path.as_posix(),
        )
        last_value = [0]

        def file_progress(value: int, _base: int = completed_bytes) -> None:
            last_value[0] = max(0, value)
            state.downloaded = _base + last_value[0]
            emit()

        try:
            http.download_file(
                spec,
                progress=file_progress,
                cancel=cancel,
                pause=pause,
            )
            downloaded_paths.append(dest)
            outcome.downloaded_files += 1
            outcome.downloaded_bytes += item.size or 0
            state.files_done += 1
            completed_bytes += item.size or last_value[0]
            state.downloaded = completed_bytes
            state.total = max(state.total, completed_bytes)
            emit(force=True)
        except CancelledError:
            for path in downloaded_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                try:
                    path.with_name(path.name + ".part").unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        except (DownloadError, OSError) as exc:
            failures.append(f"{item.path}：{exc}")
            log(f"整合包文件失败：{item.path}：{exc}")
    outcome.failed_files = failures
    outcome.complete = not failures
    if write_marker:
        write_modpack_marker(plan, outcome)
    if failures:
        detail = "\n".join(f"  - {item}" for item in failures[:8])
        raise ContentError(
            f"整合包安装未完全完成（{len(failures)} 个文件失败）：\n{detail}\n"
            f"实例目录：{instance_dir}"
        )
    emit(force=True)
    return outcome


def download_modpack_archive(
    project: ContentProject,
    version: ContentVersion,
    file: ContentFile | None,
    *,
    client: HttpClient | None = None,
    progress: Callable[[ContentProgress], None] | None = None,
    cancel: threading.Event | None = None,
    pause: PauseToken | None = None,
    confirmed: bool = False,
    logger: Callable[[str], None] | None = None,
    cache_root: Path | None = None,
) -> tuple[Path, ModpackIndex]:
    """Download a ``.mrpack`` to the cache and return its parsed index."""
    if not confirmed:
        raise ContentError("尚未确认下载并安装整合包。")
    log = logger or (lambda _message: None)
    file = file or version.primary_file
    if file is None:
        raise ContentError("该整合包版本没有可下载的文件。")
    filename = sanitize_content_filename(file.filename, "modpack")
    if not file.sha1:
        raise ContentError("整合包文件缺少 SHA-1，已拒绝自动下载。")
    if not file.url:
        raise ContentError(
            f"整合包没有可用下载地址，请打开项目页面手动下载：{project.page_url}"
        )
    _validate_content_url(file.url)
    download_dir = (cache_root or cache_dir("content")) / "modpacks"
    archive_path = download_dir / f"{file.sha1[:12]}-{filename}"
    http = client or _default_client(log)
    archive_total = file.size or 0
    state = ContentProgress(phase="下载整合包", total=archive_total, files_total=1)
    last_emit = [0.0]

    def emit_archive(value: int) -> None:
        state.downloaded = max(0, value)
        state.current = filename
        if progress is None:
            return
        now = time.monotonic()
        if now - last_emit[0] < 0.1 and value < archive_total:
            return
        last_emit[0] = now
        try:
            progress(
                ContentProgress(
                    phase=state.phase,
                    current=state.current,
                    downloaded=state.downloaded,
                    total=state.total,
                    files_done=0,
                    files_total=1,
                )
            )
        except Exception:
            pass

    try:
        download_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ContentError(f"无法创建整合包缓存目录：{download_dir}\n{exc}") from exc
    if not _file_matches(archive_path, file.sha1, file.size):
        http.validate_initial(file.url)
        http.download_file(
            DownloadSpec(
                dest=archive_path,
                url=file.url,
                sha1=file.sha1,
                size=file.size or None,
                label=f"{project.title} / {filename}",
            ),
            progress=emit_archive,
            cancel=cancel,
            pause=pause,
        )
    return archive_path, read_mrpack(archive_path)


def download_and_install_modpack(
    project: ContentProject,
    version: ContentVersion,
    file: ContentFile | None,
    game_root: Path,
    *,
    slug: str = "",
    overwrite: bool = False,
    client: HttpClient | None = None,
    progress: Callable[[ContentProgress], None] | None = None,
    cancel: threading.Event | None = None,
    pause: PauseToken | None = None,
    confirmed: bool = False,
    logger: Callable[[str], None] | None = None,
    cache_root: Path | None = None,
) -> ModpackOutcome:
    """Download a ``.mrpack`` to the cache, then install a content instance."""
    log = logger or (lambda _message: None)
    http = client or _default_client(log)
    archive_path, index = download_modpack_archive(
        project,
        version,
        file,
        client=http,
        progress=progress,
        cancel=cancel,
        pause=pause,
        confirmed=confirmed,
        logger=log,
        cache_root=cache_root,
    )
    plan = build_modpack_plan(
        index, game_root, slug=slug or project.slug, overwrite=overwrite
    )

    base_downloaded = (
        (file.size if file is not None else 0) or archive_path.stat().st_size
    )
    combined_total = base_downloaded + sum(
        item.size or 0 for item in index.files if item.client_supported
    )

    def combined_progress(inner: ContentProgress) -> None:
        if progress is None:
            return
        try:
            progress(
                ContentProgress(
                    phase=inner.phase,
                    current=inner.current,
                    downloaded=base_downloaded + inner.downloaded,
                    total=combined_total,
                    files_done=inner.files_done,
                    files_total=inner.files_total,
                )
            )
        except Exception:
            pass

    return install_modpack(
        plan,
        client=http,
        progress=combined_progress if progress is not None else None,
        cancel=cancel,
        pause=pause,
        confirmed=True,
        logger=log,
    )


# ---------------------------------------------------------------------------
# Formatting helpers for UI/CLI
# ---------------------------------------------------------------------------


def format_search_result(result: ContentSearchResult) -> str:
    if not result.projects:
        return "没有找到匹配的内容。"
    lines = [f"共 {result.total} 个结果（显示 {len(result.projects)} 个）："]
    for index, item in enumerate(result.projects, 1):
        lines.append(
            f"{index:>2}. {item.title}  [{item.type_label}]  {item.author}\n"
            f"    {item.description[:120]}\n"
            f"    下载 {item.downloads:,} · 更新 {item.date_text} · "
            f"{item.page_url}"
        )
    return "\n".join(lines)


def format_versions(project: ContentProject, versions: Sequence[ContentVersion]) -> str:
    if not versions:
        return f"{project.title} 没有匹配的版本。"
    lines = [f"{project.title}：{len(versions)} 个版本"]
    for item in versions[:40]:
        file = item.primary_file
        size = human_size(file.size) if file else "—"
        lines.append(
            f"- {item.version_number} [{item.type_label}] "
            f"{item.game_version_text} / {item.loader_text} · "
            f"{item.date_text} · {size}"
        )
    if len(versions) > 40:
        lines.append(f"… 另有 {len(versions) - 40} 个版本")
    return "\n".join(lines)
