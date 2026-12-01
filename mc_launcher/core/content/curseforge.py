"""CurseForge API content source adapter."""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from ..errors import VersionError
from ..net import CONTENT_HOSTS, DownloadError, HttpClient
from ..safety import safe_component
from ..storage import cache_dir
from .models import (
    CONTENT_LOADERS,
    CONTENT_TYPES,
    CURSEFORGE_API,
    CURSEFORGE_CLASS_IDS,
    CURSEFORGE_DEPENDENCY_TYPES,
    CURSEFORGE_GAME_ID,
    CURSEFORGE_LOADER_IDS,
    CURSEFORGE_MANIFEST_BATCH,
    CURSEFORGE_MANIFEST_EXTENSIONS,
    CURSEFORGE_SORT_FIELDS,
    MAX_CONTENT_FILE_BYTES,
    MAX_FILENAME_LENGTH,
    MAX_JSON_BYTES,
    MAX_SEARCH_LIMIT,
    MAX_TAG_BYTES,
    SOURCE_CURSEFORGE,
    USER_AGENT,
    ContentCategory,
    ContentDependency,
    ContentError,
    ContentFile,
    ContentGameVersion,
    ContentProject,
    ContentSearchResult,
    ContentVersion,
    CurseForgeManifestFile,
    ModpackFile,
    _VERSIONISH_RE,
    _clamp_limit,
    _clean_id,
    _optional_int,
    _optional_text,
    _project_page_url,
    _sha1_or_empty,
    _validate_content_url,
    parse_content_time,
)
from .sources import ContentSource

class CurseForgeSource(ContentSource):
    id = SOURCE_CURSEFORGE
    name = "CurseForge"
    requires_key = True

    def __init__(
        self,
        api_key: str = "",
        *,
        client: HttpClient | None = None,
        cache_root: Path | None = None,
        logger: Callable[[str], None] | None = None,
        timeout: float = 20.0,
        segments: int = 4,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self._log = logger or (lambda _message: None)
        self.client = client or HttpClient(
            CONTENT_HOSTS,
            strict_redirects=False,
            timeout=timeout,
            retries=1,
            segments=max(0, min(8, int(segments))),
            logger=self._log,
        )
        self.cache_root = cache_root or cache_dir("content")
        self._category_cache: dict[str, list[ContentCategory]] = {}

    def enabled(self) -> bool:
        return bool(self.api_key)

    def missing_key_message(self) -> str:
        return (
            "CurseForge 需要 API Key。\n"
            "请到 https://console.curseforge.com/ 申请 Key，"
            "然后在“内容 / 资源”页点击“CurseForge Key…”保存到本机配置。\n"
            "Key 只保存在本机 config.json，不会写入日志或发布包。"
        )

    def _require_key(self) -> None:
        if not self.api_key:
            raise ContentError(self.missing_key_message())

    def _get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        max_size: int = MAX_JSON_BYTES,
    ) -> Any:
        self._require_key()
        url = CURSEFORGE_API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            payload = self.client.read_bytes(
                url,
                max_size=max_size,
                headers={
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                    "x-api-key": self.api_key,
                },
            )
        except DownloadError as exc:
            text = str(exc)
            if "HTTP 403" in text:
                raise ContentError(
                    "CurseForge 拒绝了请求（HTTP 403）。请检查 API Key 是否正确、"
                    "是否已启用 CurseForge API 访问。"
                ) from exc
            if "HTTP 429" in text:
                raise ContentError("CurseForge 请求过于频繁（429），请稍后再试。") from exc
            raise ContentError(f"无法访问 CurseForge：{text}") from exc
        try:
            data = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ContentError(f"CurseForge 返回的内容不是有效 JSON：{exc}") from exc
        return data

    def _post_json(
        self,
        path: str,
        body: dict[str, Any],
    ) -> Any:
        self._require_key()
        url = CURSEFORGE_API + path
        try:
            status, payload = self.client.post_json(
                url,
                body,
                headers={
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                    "x-api-key": self.api_key,
                },
            )
        except DownloadError as exc:
            text = str(exc)
            if "HTTP 403" in text:
                raise ContentError(
                    "CurseForge 拒绝了请求（HTTP 403）。请检查 API Key 是否正确、"
                    "是否已启用 CurseForge API 访问。"
                ) from exc
            if "HTTP 429" in text:
                raise ContentError("CurseForge 请求过于频繁（429），请稍后再试。") from exc
            raise ContentError(f"无法访问 CurseForge：{text}") from exc
        if status == 403:
            raise ContentError(
                "CurseForge 拒绝了请求（HTTP 403）。请检查 API Key 是否正确、"
                "是否已启用 CurseForge API 访问。"
            )
        if status == 429:
            raise ContentError("CurseForge 请求过于频繁（429），请稍后再试。")
        if status < 200 or status >= 300:
            raise ContentError(f"CurseForge 接口返回 HTTP {status}。")
        if len(payload) > MAX_JSON_BYTES:
            raise ContentError("CurseForge 响应体过大，已拒绝。")
        try:
            data = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ContentError(f"CurseForge 返回的内容不是有效 JSON：{exc}") from exc
        return data

    def resolve_manifest_files(
        self,
        entries: Sequence[CurseForgeManifestFile],
    ) -> tuple[list[ModpackFile], list[str]]:
        """Resolve CurseForge ``manifest.json`` entries via ``POST /mods/files``.

        Only files with an allowlisted HTTPS ``downloadUrl``, a SHA-1 hash and
        a safe ``.jar``/``.zip`` filename are returned for automatic download.
        Files opted out of third-party distribution (``downloadUrl=null``),
        missing hashes or missing from the API are returned in ``manual_notes``
        with their CurseForge web links instead of failing silently or
        bypassing security checks.
        """
        self._require_key()
        ordered = list(entries)
        if not ordered:
            return [], []

        by_file_id: dict[int, dict[str, Any]] = {}
        unique_ids: list[int] = []
        seen_ids: set[int] = set()
        for entry in ordered:
            if entry.file_id not in seen_ids:
                seen_ids.add(entry.file_id)
                unique_ids.append(entry.file_id)

        for start in range(0, len(unique_ids), CURSEFORGE_MANIFEST_BATCH):
            batch = unique_ids[start : start + CURSEFORGE_MANIFEST_BATCH]
            data = self._post_json("/mods/files", {"fileIds": batch})
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                raise ContentError("CurseForge 批量文件响应格式错误。")
            for raw in data["data"]:
                if not isinstance(raw, dict):
                    continue
                raw_id = _optional_int(raw.get("id"), default=0, maximum=2**63 - 1)
                if raw_id > 0:
                    by_file_id[raw_id] = raw

        resolved: list[ModpackFile] = []
        manual_notes: list[str] = []
        for entry in ordered:
            raw = by_file_id.get(entry.file_id)
            if raw is None:
                manual_notes.append(
                    f"projectID={entry.project_id} fileID={entry.file_id}：未在 CurseForge 找到文件 | {entry.manual_url}"
                )
                continue
            raw_mod_id = _optional_int(raw.get("modId"), default=0, maximum=2**63 - 1)
            if raw_mod_id and raw_mod_id != entry.project_id:
                manual_notes.append(
                    f"projectID={entry.project_id} fileID={entry.file_id}：返回的项目 ID（{raw_mod_id}）不匹配，已拒绝 | {entry.manual_url}"
                )
                continue
            raw_name = _optional_text(raw.get("fileName"), maximum=200)
            try:
                safe_name = safe_component(
                    raw_name, what="CurseForge 文件名", max_length=MAX_FILENAME_LENGTH
                )
            except VersionError:
                manual_notes.append(
                    f"projectID={entry.project_id} fileID={entry.file_id}：文件名不安全（{raw_name!r}） | {entry.manual_url}"
                )
                continue
            lower_name = safe_name.lower()
            if not any(lower_name.endswith(ext) for ext in CURSEFORGE_MANIFEST_EXTENSIONS):
                manual_notes.append(
                    f"{safe_name}（projectID={entry.project_id} fileID={entry.file_id}）：不支持的扩展名，已拒绝自动下载 | {entry.manual_url}"
                )
                continue
            download_url = raw.get("downloadUrl")
            if not isinstance(download_url, str) or not download_url.strip():
                manual_notes.append(
                    f"{safe_name}（projectID={entry.project_id} fileID={entry.file_id}）：作者禁止第三方自动下载 | {entry.manual_url}"
                )
                continue
            try:
                validated_url = _validate_content_url(
                    download_url.strip(), what="CurseForge 整合包文件地址"
                )
            except ContentError as exc:
                manual_notes.append(
                    f"{safe_name}（projectID={entry.project_id} fileID={entry.file_id}）：{exc} | {entry.manual_url}"
                )
                continue
            hashes = raw.get("hashes") if isinstance(raw.get("hashes"), list) else []
            sha1 = ""
            for item in hashes:
                if isinstance(item, dict) and item.get("algo") == 1:
                    sha1 = _sha1_or_empty(item.get("value"))
                    break
            if not sha1:
                manual_notes.append(
                    f"{safe_name}（projectID={entry.project_id} fileID={entry.file_id}）：缺少 SHA-1，已拒绝自动下载 | {entry.manual_url}"
                )
                continue
            target_folder = "mods" if lower_name.endswith(".jar") else "resourcepacks"
            resolved.append(
                ModpackFile(
                    path=Path(target_folder) / safe_name,
                    urls=(validated_url,),
                    sha1=sha1,
                    size=_optional_int(
                        raw.get("fileLength"), maximum=MAX_CONTENT_FILE_BYTES
                    ),
                    env_client="required" if entry.required else "optional",
                    env_server="required" if entry.required else "optional",
                )
            )
        return resolved, manual_notes

    def _loader_id(self, loader: str) -> int:
        return CURSEFORGE_LOADER_IDS.get((loader or "").strip().lower(), 0)

    def _category_id(self, name: str, content_type: str) -> int:
        name = (name or "").strip()
        if not name:
            return 0
        for item in self.categories(content_type):
            if item.id and (item.name == name or item.id == name):
                try:
                    return int(item.id)
                except ValueError:
                    return 0
        return 0

    def search(
        self,
        query: str,
        content_type: str,
        *,
        game_version: str = "",
        loader: str = "",
        category: str = "",
        sort: str = "relevance",
        offset: int = 0,
        limit: int = 20,
    ) -> ContentSearchResult:
        if content_type not in CONTENT_TYPES:
            raise ContentError(f"未知内容类型：{content_type}")
        params: dict[str, Any] = {
            "gameId": CURSEFORGE_GAME_ID,
            "classId": CURSEFORGE_CLASS_IDS[content_type],
            "searchFilter": (query or "").strip()[:100],
            "sortField": CURSEFORGE_SORT_FIELDS.get(sort, 2),
            "sortOrder": "desc",
            "pageSize": _clamp_limit(limit),
            "index": max(0, int(offset)),
        }
        if game_version.strip():
            params["gameVersion"] = game_version.strip()
        loader_id = self._loader_id(loader)
        if loader_id and content_type in ("mod", "modpack"):
            params["modLoaderType"] = loader_id
        category_id = self._category_id(category, content_type)
        if category_id:
            params["categoryId"] = category_id
        data = self._get_json("/mods/search", params)
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ContentError("CurseForge 搜索响应格式错误。")
        pagination = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        projects = []
        for raw in data["data"][:MAX_SEARCH_LIMIT]:
            if not isinstance(raw, dict):
                continue
            parsed = self._parse_mod(raw, content_type)
            if parsed is not None:
                projects.append(parsed)
        return ContentSearchResult(
            projects=projects,
            total=_optional_int(pagination.get("totalCount"), maximum=2**31 - 1),
            offset=_optional_int(pagination.get("index"), maximum=10000),
            limit=_optional_int(
                pagination.get("pageSize"), default=len(projects), maximum=MAX_SEARCH_LIMIT
            ),
            source=self.id,
        )

    def _parse_mod(self, data: dict[str, Any], content_type: str) -> ContentProject | None:
        try:
            mod_id = _clean_id(data.get("id"), "项目 ID")
        except ContentError:
            return None
        slug = _optional_text(data.get("slug"), maximum=120) or mod_id
        authors = data.get("authors")
        author = ""
        if isinstance(authors, list) and authors and isinstance(authors[0], dict):
            author = _optional_text(authors[0].get("name"), maximum=120)
        categories = []
        raw_categories = data.get("categories")
        if isinstance(raw_categories, list):
            categories = tuple(
                _optional_text(item.get("name"), maximum=60)
                for item in raw_categories
                if isinstance(item, dict) and item.get("name")
            )[:24]
        links = data.get("links") if isinstance(data.get("links"), dict) else {}
        logo = data.get("logo")
        icon_url = ""
        if isinstance(logo, dict):
            icon_url = _optional_text(logo.get("thumbnailUrl") or logo.get("url"), maximum=1024)
        latest_files = data.get("latestFiles")
        latest_version = ""
        if isinstance(latest_files, list) and latest_files and isinstance(latest_files[0], dict):
            latest_version = _optional_text(
                latest_files[0].get("displayName") or latest_files[0].get("fileName"),
                maximum=80,
            )
        return ContentProject(
            id=mod_id,
            slug=slug,
            title=_optional_text(data.get("name"), maximum=200) or mod_id,
            description=_optional_text(data.get("summary")),
            author=author or "未知作者",
            project_type=content_type,
            categories=categories,
            downloads=_optional_int(data.get("downloadCount"), maximum=2**63 - 1),
            follows=_optional_int(data.get("thumbsUpCount"), maximum=2**63 - 1),
            date_modified=parse_content_time(data.get("dateModified")),
            icon_url=icon_url,
            page_url=_optional_text(links.get("websiteUrl"), maximum=1024)
            or _project_page_url(SOURCE_CURSEFORGE, content_type, slug),
            latest_version=latest_version,
            source=self.id,
        )

    def categories(self, content_type: str) -> list[ContentCategory]:
        if content_type in self._category_cache:
            return list(self._category_cache[content_type])
        class_id = CURSEFORGE_CLASS_IDS[content_type]
        data = self._get_json(
            "/categories",
            {"gameId": CURSEFORGE_GAME_ID, "classId": class_id},
            max_size=MAX_TAG_BYTES,
        )
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ContentError("CurseForge 分类响应格式错误。")
        result: list[ContentCategory] = []
        for raw in data["data"]:
            if not isinstance(raw, dict):
                continue
            name = _optional_text(raw.get("name"), maximum=60)
            if not name:
                continue
            result.append(
                ContentCategory(
                    name=name,
                    project_type=content_type,
                    icon=_optional_text(raw.get("iconUrl"), maximum=512),
                    id=str(_optional_int(raw.get("id"), maximum=2**31 - 1)),
                )
            )
        result.sort(key=lambda item: item.name)
        self._category_cache[content_type] = list(result)
        return result

    def loaders(self) -> list[str]:
        return list(CONTENT_LOADERS)

    def game_versions(self) -> list[ContentGameVersion]:
        data = self._get_json("/minecraft/version", max_size=MAX_TAG_BYTES)
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            return []
        result: list[ContentGameVersion] = []
        for raw in data["data"]:
            if not isinstance(raw, dict):
                continue
            version = _optional_text(
                raw.get("versionString") or raw.get("name"), maximum=64
            )
            if not version or not _VERSIONISH_RE.fullmatch(version):
                continue
            result.append(
                ContentGameVersion(
                    version=version,
                    version_type="release",
                    date=parse_content_time(raw.get("dateModified")),
                )
            )
        return result

    def versions(
        self,
        project_id: str,
        *,
        game_version: str = "",
        loader: str = "",
    ) -> list[ContentVersion]:
        project_id = _clean_id(project_id, "项目 ID")
        params: dict[str, Any] = {
            "pageSize": 50,
            "index": 0,
        }
        if game_version.strip():
            params["gameVersion"] = game_version.strip()
        loader_id = self._loader_id(loader)
        if loader_id:
            params["modLoaderType"] = loader_id
        data = self._get_json(
            f"/mods/{urllib.parse.quote(project_id)}/files", params
        )
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ContentError("CurseForge 文件响应格式错误。")
        result: list[ContentVersion] = []
        for raw in data["data"]:
            if not isinstance(raw, dict):
                continue
            parsed = self._parse_file(raw, project_id)
            if parsed is not None:
                result.append(parsed)
        result.sort(
            key=lambda item: item.date_published
            or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        return result

    def _parse_file(self, data: dict[str, Any], project_id: str) -> ContentVersion | None:
        try:
            file_id = _clean_id(data.get("id"), "文件 ID")
        except ContentError:
            return None
        display = _optional_text(
            data.get("displayName") or data.get("fileName"), maximum=200
        ) or file_id
        file_name = _optional_text(data.get("fileName"), maximum=200) or display
        download_url = data.get("downloadUrl")
        if not isinstance(download_url, str):
            download_url = ""
        hashes = data.get("hashes") if isinstance(data.get("hashes"), list) else []
        sha1 = ""
        for item in hashes:
            if not isinstance(item, dict):
                continue
            if item.get("algo") == 1:
                sha1 = _sha1_or_empty(item.get("value"))
                break
        release_type = _optional_int(data.get("releaseType"), default=1)
        version_type = {1: "release", 2: "beta", 3: "alpha"}.get(release_type, "release")
        game_versions = []
        loaders = []
        raw_game_versions = data.get("gameVersions")
        if isinstance(raw_game_versions, list):
            for item in raw_game_versions:
                if not isinstance(item, str):
                    continue
                lowered = item.strip().lower()
                if lowered in CONTENT_LOADERS:
                    loaders.append(lowered)
                elif _VERSIONISH_RE.fullmatch(item.strip()):
                    game_versions.append(item.strip())
        dependencies = []
        raw_dependencies = data.get("dependencies")
        if isinstance(raw_dependencies, list):
            for item in raw_dependencies:
                if not isinstance(item, dict):
                    continue
                try:
                    dependency_id = _clean_id(item.get("modId"), "依赖项目 ID")
                except ContentError:
                    continue
                relation = _optional_int(item.get("relationType"), default=3)
                dependencies.append(
                    ContentDependency(
                        project_id=dependency_id,
                        dependency_type=CURSEFORGE_DEPENDENCY_TYPES.get(
                            relation, "required"
                        ),
                    )
                )
        file = ContentFile(
            filename=file_name,
            url=download_url,
            size=_optional_int(data.get("fileLength"), maximum=MAX_CONTENT_FILE_BYTES),
            sha1=sha1,
            primary=True,
        )
        return ContentVersion(
            id=file_id,
            project_id=project_id,
            version_number=display,
            name=display,
            game_versions=tuple(dict.fromkeys(game_versions)),
            loaders=tuple(dict.fromkeys(loaders)),
            version_type=version_type,
            date_published=parse_content_time(data.get("fileDate")),
            downloads=_optional_int(data.get("downloadCount"), maximum=2**63 - 1),
            files=(file,),
            dependencies=tuple(dependencies),
            source=self.id,
        )

    def project(self, project_id: str) -> ContentProject:
        project_id = _clean_id(project_id, "项目 ID")
        data = self._get_json(f"/mods/{urllib.parse.quote(project_id)}")
        if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
            raise ContentError("CurseForge 项目响应格式错误。")
        parsed = self._parse_mod(data["data"], "mod")
        if parsed is None:
            raise ContentError("CurseForge 项目数据无效。")
        return parsed


