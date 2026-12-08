"""Content source abstractions and Modrinth API adapter."""

from __future__ import annotations

import json
import os
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from ..net import DownloadError, HttpClient
from ..storage import cache_dir
from .models import (
    CONTENT_LOADERS,
    CONTENT_TYPES,
    MAX_CONTENT_FILE_BYTES,
    MAX_JSON_BYTES,
    MAX_SEARCH_LIMIT,
    MAX_TAG_BYTES,
    MAX_VERSIONS,
    MODRINTH_API,
    SORT_OPTIONS,
    SOURCE_CURSEFORGE,
    SOURCE_MODRINTH,
    TAGS_TTL_SECONDS,
    USER_AGENT,
    ContentCategory,
    ContentDependency,
    ContentError,
    ContentFile,
    ContentGameVersion,
    ContentProject,
    ContentSearchResult,
    ContentVersion,
    _clamp_limit,
    _clean_id,
    _optional_int,
    _optional_text,
    _project_page_url,
    _sha1_or_empty,
    _sha512_or_empty,
    _string_list,
    build_facets,
    parse_content_time,
)

def _parse_modrinth_project(data: dict[str, Any], *, source: str = SOURCE_MODRINTH) -> ContentProject:
    project_id = _clean_id(data.get("project_id") or data.get("id"), "项目 ID")
    slug = _optional_text(data.get("slug"), maximum=120)
    project_type = _optional_text(
        data.get("project_type") or data.get("type"), maximum=32
    ) or "mod"
    categories = _string_list(
        data.get("display_categories") or data.get("categories"), maximum=24
    )
    author = _optional_text(data.get("author"), maximum=120)
    if not author:
        organization = data.get("organization")
        if isinstance(organization, str):
            author = organization[:120]
    page_url = _project_page_url(SOURCE_MODRINTH, project_type, slug or project_id)
    return ContentProject(
        id=project_id,
        slug=slug or project_id,
        title=_optional_text(data.get("title") or data.get("name"), maximum=200)
        or project_id,
        description=_optional_text(data.get("description") or data.get("summary")),
        author=author or "未知作者",
        project_type=project_type,
        categories=categories,
        downloads=_optional_int(data.get("downloads"), maximum=2**63 - 1),
        follows=_optional_int(
            data.get("follows") or data.get("followers"), maximum=2**63 - 1
        ),
        date_modified=parse_content_time(data.get("date_modified") or data.get("updated")),
        icon_url=_optional_text(data.get("icon_url"), maximum=1024),
        page_url=page_url,
        latest_version=_optional_text(data.get("latest_version"), maximum=80),
        source=source,
    )


def _parse_modrinth_file(data: object) -> ContentFile | None:
    if not isinstance(data, dict):
        return None
    filename = data.get("filename")
    url = data.get("url")
    if not isinstance(filename, str) or not filename.strip():
        return None
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    hashes = data.get("hashes") if isinstance(data.get("hashes"), dict) else {}
    return ContentFile(
        filename=filename.strip(),
        url=url,
        size=_optional_int(data.get("size"), maximum=MAX_CONTENT_FILE_BYTES),
        sha1=_sha1_or_empty(hashes.get("sha1")),
        sha512=_sha512_or_empty(hashes.get("sha512")),
        primary=bool(data.get("primary")),
    )


def _parse_modrinth_dependency(data: object) -> ContentDependency | None:
    if not isinstance(data, dict):
        return None
    project_id = data.get("project_id")
    try:
        project_id = _clean_id(project_id, "依赖项目 ID")
    except ContentError:
        return None
    dependency_type = _optional_text(data.get("dependency_type"), maximum=24) or "required"
    if dependency_type not in ("required", "optional", "incompatible", "embedded"):
        dependency_type = "required"
    return ContentDependency(
        project_id=project_id,
        dependency_type=dependency_type,
        version_id=_optional_text(data.get("version_id"), maximum=80),
        file_name=_optional_text(data.get("file_name"), maximum=200),
    )


def _parse_modrinth_version(
    data: object, *, default_project_id: str = "", source: str = SOURCE_MODRINTH
) -> ContentVersion | None:
    if not isinstance(data, dict):
        return None
    try:
        version_id = _clean_id(data.get("id"), "版本 ID")
        project_id = _clean_id(
            data.get("project_id") or default_project_id, "项目 ID"
        )
    except ContentError:
        return None
    files = tuple(
        item
        for item in (_parse_modrinth_file(raw) for raw in (data.get("files") or []))
        if item is not None
    )
    dependencies = tuple(
        item
        for item in (
            _parse_modrinth_dependency(raw)
            for raw in (data.get("dependencies") or [])
        )
        if item is not None
    )
    version_type = _optional_text(data.get("version_type"), maximum=16) or "release"
    if version_type not in ("release", "beta", "alpha"):
        version_type = "release"
    return ContentVersion(
        id=version_id,
        project_id=project_id,
        version_number=_optional_text(
            data.get("version_number"), maximum=80
        )
        or version_id,
        name=_optional_text(data.get("name"), maximum=200),
        game_versions=_string_list(data.get("game_versions"), maximum=200),
        loaders=_string_list(data.get("loaders"), maximum=16, item_length=32),
        version_type=version_type,
        date_published=parse_content_time(data.get("date_published")),
        downloads=_optional_int(data.get("downloads"), maximum=2**63 - 1),
        files=files,
        dependencies=dependencies,
        source=source,
    )



# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


class ContentSource:
    id = ""
    name = ""
    requires_key = False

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
        raise NotImplementedError

    def categories(self, content_type: str) -> list[ContentCategory]:
        raise NotImplementedError

    def loaders(self) -> list[str]:
        raise NotImplementedError

    def game_versions(self) -> list[ContentGameVersion]:
        raise NotImplementedError

    def versions(
        self,
        project_id: str,
        *,
        game_version: str = "",
        loader: str = "",
    ) -> list[ContentVersion]:
        raise NotImplementedError

    def project(self, project_id: str) -> ContentProject:
        raise NotImplementedError

    def version(self, version_id: str) -> ContentVersion | None:
        return None

    def enabled(self) -> bool:
        return True



class ModrinthSource(ContentSource):
    id = SOURCE_MODRINTH
    name = "Modrinth"

    def __init__(
        self,
        *,
        client: HttpClient | None = None,
        cache_root: Path | None = None,
        logger: Callable[[str], None] | None = None,
        timeout: float = 20.0,
        segments: int = 4,
    ) -> None:
        self._log = logger or (lambda _message: None)
        self.client = client or HttpClient(
            timeout=timeout,
            retries=1,
            segments=max(0, min(8, int(segments))),
            logger=self._log,
        )
        self.cache_root = cache_root or cache_dir("content")
        self._tag_cache: dict[str, list[Any]] = {}

    # -- HTTP -------------------------------------------------------

    def _get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        max_size: int = MAX_JSON_BYTES,
    ) -> Any:
        url = MODRINTH_API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            payload = self.client.read_bytes(
                url,
                max_size=max_size,
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            )
        except DownloadError as exc:
            raise ContentError(self._describe_http_error(exc, url)) from exc
        try:
            data = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ContentError(f"Modrinth 返回的内容不是有效 JSON：{exc}") from exc
        return data

    @staticmethod
    def _describe_http_error(exc: Exception, url: str) -> str:
        text = str(exc)
        if "HTTP 429" in text:
            return "Modrinth 请求过于频繁（429），请稍后再试。"
        if "HTTP 5" in text:
            return "Modrinth 服务器暂时不可用，请稍后重试。"
        return f"无法访问 Modrinth：{text}"

    def _tag(self, name: str, loader: Callable[[], Any]) -> list[Any]:
        if name in self._tag_cache:
            return self._tag_cache[name]
        path = self.cache_root / "tags" / f"{name}.json"
        cached: list[Any] | None = None
        if path.is_file():
            try:
                wrapper = json.loads(path.read_text(encoding="utf-8-sig"))
                if (
                    isinstance(wrapper, dict)
                    and wrapper.get("schema") == 1
                    and time.time() - float(wrapper.get("saved_at") or 0) < TAGS_TTL_SECONDS
                ):
                    data = wrapper.get("data")
                    if isinstance(data, list):
                        cached = data
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                cached = None
        if cached is None:
            try:
                data = loader()
                if not isinstance(data, list):
                    raise ContentError("Modrinth 标签接口返回了意外的数据。")
                cached = data
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = path.with_name(path.name + ".tmp")
                    temporary.write_text(
                        json.dumps(
                            {"schema": 1, "saved_at": time.time(), "data": data},
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    os.replace(temporary, path)
                except OSError:
                    pass
            except ContentError:
                # Offline fallback: an old cache is better than no categories.
                if not path.is_file():
                    raise
                try:
                    wrapper = json.loads(path.read_text(encoding="utf-8-sig"))
                    data = wrapper.get("data") if isinstance(wrapper, dict) else None
                    if not isinstance(data, list):
                        raise
                    cached = data
                    self._log("Modrinth 标签请求失败，使用本地缓存。")
                except Exception:
                    raise
        self._tag_cache[name] = list(cached or [])
        return self._tag_cache[name]

    # -- Read-only API ---------------------------------------------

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
        index = "relevance"
        for key, _label in SORT_OPTIONS:
            if key == sort:
                index = key
                break
        params: dict[str, Any] = {
            "query": (query or "").strip()[:120],
            "limit": _clamp_limit(limit),
            "offset": max(0, min(10000, int(offset))),
            "index": index,
            "facets": json.dumps(
                build_facets(content_type, game_version, loader, category),
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        }
        data = self._get_json("/search", params)
        if not isinstance(data, dict):
            raise ContentError("Modrinth 搜索响应格式错误。")
        raw_hits = data.get("hits")
        if not isinstance(raw_hits, list):
            raise ContentError("Modrinth 搜索响应缺少 hits。")
        projects: list[ContentProject] = []
        for raw in raw_hits[:MAX_SEARCH_LIMIT]:
            if not isinstance(raw, dict):
                continue
            try:
                projects.append(_parse_modrinth_project(raw))
            except ContentError:
                continue
        return ContentSearchResult(
            projects=projects,
            total=_optional_int(data.get("total_hits"), maximum=2**31 - 1),
            offset=_optional_int(data.get("offset"), maximum=10000),
            limit=_optional_int(data.get("limit"), default=len(projects), maximum=MAX_SEARCH_LIMIT),
            source=self.id,
        )

    def categories(self, content_type: str) -> list[ContentCategory]:
        if content_type not in CONTENT_TYPES:
            raise ContentError(f"未知内容类型：{content_type}")
        raw = self._tag("categories", lambda: self._get_json("/tag/category", max_size=MAX_TAG_BYTES))
        lookup_type = "mod" if content_type == "datapack" else content_type
        result: list[ContentCategory] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            if item.get("project_type") != lookup_type:
                continue
            # "resolutions"/"features"/"performance impact" are useful filters
            # but not categories; keep the combo focused.
            if item.get("header") != "categories":
                continue
            name = _optional_text(item.get("name"), maximum=60)
            if not name:
                continue
            result.append(
                ContentCategory(
                    name=name,
                    project_type=content_type,
                    header=_optional_text(item.get("header"), maximum=40),
                    icon=_optional_text(item.get("icon"), maximum=512),
                    id=name,
                )
            )
        result.sort(key=lambda item: item.name)
        return result

    def loaders(self) -> list[str]:
        raw = self._tag("loaders", lambda: self._get_json("/tag/loader", max_size=MAX_TAG_BYTES))
        names = {
            _optional_text(item.get("name"), maximum=32).lower()
            for item in raw
            if isinstance(item, dict) and item.get("name")
        }
        return [name for name in CONTENT_LOADERS if name in names] + sorted(
            name for name in names if name not in CONTENT_LOADERS and name in ("datapack", "iris")
        )

    def game_versions(self) -> list[ContentGameVersion]:
        raw = self._tag(
            "game_versions",
            lambda: self._get_json("/tag/game_version", max_size=MAX_TAG_BYTES),
        )
        result: list[ContentGameVersion] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            version = _optional_text(item.get("version"), maximum=64)
            if not version:
                continue
            result.append(
                ContentGameVersion(
                    version=version,
                    version_type=_optional_text(item.get("version_type"), maximum=16),
                    date=parse_content_time(item.get("date")),
                )
            )
        result.sort(
            key=lambda item: item.date or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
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
        params: dict[str, Any] = {}
        if game_version.strip():
            params["game_versions"] = json.dumps(
                [game_version.strip()], separators=(",", ":")
            )
        if loader.strip():
            params["loaders"] = json.dumps(
                [loader.strip().lower()], separators=(",", ":")
            )
        data = self._get_json(
            f"/project/{urllib.parse.quote(project_id)}/version",
            params or None,
            max_size=MAX_JSON_BYTES,
        )
        if not isinstance(data, list):
            raise ContentError("Modrinth 版本响应格式错误。")
        if len(data) > MAX_VERSIONS:
            raise ContentError("Modrinth 返回的版本数量异常，已拒绝解析。")
        result: list[ContentVersion] = []
        for raw in data:
            parsed = _parse_modrinth_version(raw, default_project_id=project_id)
            if parsed is not None:
                result.append(parsed)
        # Server-side filtering is authoritative, but keep a local check so a
        # proxy that ignores query parameters cannot silently show invalid
        # versions for the selected game version/loader.
        if game_version.strip():
            result = [item for item in result if game_version.strip() in item.game_versions]
        if loader.strip():
            wanted = loader.strip().lower()
            result = [
                item
                for item in result
                if wanted in {value.lower() for value in item.loaders}
            ]
        result.sort(
            key=lambda item: item.date_published
            or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        return result

    def project(self, project_id: str) -> ContentProject:
        project_id = _clean_id(project_id, "项目 ID")
        data = self._get_json(
            f"/project/{urllib.parse.quote(project_id)}", max_size=MAX_JSON_BYTES
        )
        if not isinstance(data, dict):
            raise ContentError("Modrinth 项目响应格式错误。")
        return _parse_modrinth_project(data)

    def version(self, version_id: str) -> ContentVersion | None:
        version_id = _clean_id(version_id, "版本 ID")
        data = self._get_json(
            f"/version/{urllib.parse.quote(version_id)}", max_size=MAX_JSON_BYTES
        )
        if not isinstance(data, dict):
            return None
        return _parse_modrinth_version(data)

    def projects(self, ids: Iterable[str]) -> list[ContentProject]:
        cleaned = []
        for item in ids:
            try:
                cleaned.append(_clean_id(item, "项目 ID"))
            except ContentError:
                continue
        if not cleaned:
            return []
        data = self._get_json(
            "/projects",
            {"ids": json.dumps(cleaned[:50], separators=(",", ":"))},
            max_size=MAX_JSON_BYTES,
        )
        if not isinstance(data, list):
            return []
        result = []
        for raw in data:
            if not isinstance(raw, dict):
                continue
            try:
                result.append(_parse_modrinth_project(raw))
            except ContentError:
                continue
        return result



def get_content_source(
    source_id: str = SOURCE_MODRINTH,
    *,
    api_key: str | None = None,
    client: HttpClient | None = None,
    cache_root: Path | None = None,
    logger: Callable[[str], None] | None = None,
    segments: int = 4,
) -> ContentSource:
    key = (source_id or SOURCE_MODRINTH).strip().lower()
    if key == SOURCE_MODRINTH:
        return ModrinthSource(
            client=client,
            cache_root=cache_root,
            logger=logger,
            segments=segments,
        )
    if key == SOURCE_CURSEFORGE:
        from .curseforge import CurseForgeSource

        return CurseForgeSource(
            api_key,
            client=client,
            cache_root=cache_root,
            logger=logger,
            segments=segments,
        )
    raise ContentError(f"未知内容来源：{source_id}")


