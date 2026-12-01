"""Read-only GitHub Releases update checker (pure standard library).

Queries only ``api.github.com`` via :class:`mc_launcher.core.net.HttpClient`
with :data:`mc_launcher.core.net.UPDATE_HOSTS`, caches responses locally for
24 hours, and never downloads or executes remote binaries.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .. import APP_VERSION
from .net import UPDATE_HOSTS, DownloadError, HttpClient
from .storage import cache_dir

GITHUB_REPO = "canmengG/cmmcluncher"
LATEST_RELEASE_API_URL = (
    f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
)
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
RELEASE_URL_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/"

UPDATE_CACHE_TTL_SECONDS = 24 * 3600
MAX_RELEASE_JSON_BYTES = 512 * 1024
MAX_RELEASE_NOTES_CHARS = 4000
ENV_DISABLE_UPDATE_CHECK = "MC_LAUNCHER_DISABLE_UPDATE_CHECK"

_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class ReleaseInfo:
    """Metadata for one published GitHub Release."""

    tag_name: str
    version: str
    name: str
    html_url: str
    published_at: str = ""
    body: str = ""
    prerelease: bool = False
    draft: bool = False


@dataclass(frozen=True)
class UpdateCheckResult:
    """Result of one read-only update check."""

    current_version: str
    latest: ReleaseInfo | None = None
    has_update: bool = False
    ignored: bool = False
    from_cache: bool = False
    checked_at: float = 0.0
    error: str = ""


def parse_semver(raw: object) -> tuple[int, int, int] | None:
    """Parse ``[v]MAJOR.MINOR.PATCH`` strictly; reject pre-releases and junk."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    match = _SEMVER_RE.fullmatch(text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def normalize_version(raw: object) -> str:
    parsed = parse_semver(raw)
    if parsed is None:
        return ""
    return f"{parsed[0]}.{parsed[1]}.{parsed[2]}"


def is_newer_version(current: object, candidate: object) -> bool:
    """Return True if *candidate* is strictly newer than *current*."""
    cur = parse_semver(current)
    cand = parse_semver(candidate)
    if cur is None or cand is None:
        return False
    return cand > cur


def validate_release_url(url: object) -> str:
    """Ensure release page URL points only to this repository's HTTPS releases."""
    if not isinstance(url, str):
        return RELEASES_PAGE_URL
    if not url or len(url) > 512:
        return RELEASES_PAGE_URL
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        return RELEASES_PAGE_URL
    if url == RELEASES_PAGE_URL or url.startswith(RELEASE_URL_PREFIX):
        return url
    return RELEASES_PAGE_URL


def sanitize_release_notes(body: object) -> str:
    """Normalize line endings, strip control chars, and bound note length."""
    if not isinstance(body, str):
        return ""
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        ch for ch in text if ch in ("\n", "\t") or (ord(ch) >= 32 and ord(ch) != 127)
    ).strip()
    if len(cleaned) > MAX_RELEASE_NOTES_CHARS:
        return cleaned[: MAX_RELEASE_NOTES_CHARS - 1].rstrip() + "…"
    return cleaned


def update_cache_path() -> Path:
    return cache_dir() / "update_check.json"


def _release_to_dict(info: ReleaseInfo) -> dict:
    return {
        "tag_name": info.tag_name,
        "version": info.version,
        "name": info.name,
        "html_url": info.html_url,
        "published_at": info.published_at,
        "body": info.body,
        "prerelease": info.prerelease,
        "draft": info.draft,
    }


def _release_from_dict(data: object) -> ReleaseInfo | None:
    if not isinstance(data, dict):
        return None
    tag_name = str(data.get("tag_name") or "").strip()
    version = normalize_version(tag_name or data.get("version") or "")
    if not version:
        return None
    if bool(data.get("draft")) or bool(data.get("prerelease")):
        return None
    name = str(data.get("name") or tag_name or f"v{version}").strip()[:120]
    published_at = str(data.get("published_at") or "").strip()[:40]
    html_url = validate_release_url(data.get("html_url"))
    body = sanitize_release_notes(data.get("body"))
    return ReleaseInfo(
        tag_name=tag_name or f"v{version}",
        version=version,
        name=name,
        html_url=html_url,
        published_at=published_at,
        body=body,
        prerelease=False,
        draft=False,
    )


def read_update_cache(*, path: Path | None = None) -> tuple[float, ReleaseInfo | None] | None:
    target = path or update_cache_path()
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    checked_at = data.get("checked_at")
    if not isinstance(checked_at, (int, float)) or isinstance(checked_at, bool):
        return None
    if "latest" not in data:
        return None
    raw_latest = data.get("latest")
    if raw_latest is None:
        return float(checked_at), None
    release = _release_from_dict(raw_latest)
    if release is None:
        return None
    return float(checked_at), release


def write_update_cache(
    checked_at: float,
    latest: ReleaseInfo | None,
    *,
    path: Path | None = None,
) -> None:
    target = path or update_cache_path()
    payload = {
        "schema": 1,
        "checked_at": float(checked_at),
        "latest": _release_to_dict(latest) if latest is not None else None,
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, target)
    except OSError:
        pass


def _build_result(
    current_version: str,
    latest: ReleaseInfo | None,
    *,
    checked_at: float,
    from_cache: bool,
    ignore_version: str = "",
    error: str = "",
) -> UpdateCheckResult:
    if latest is None:
        return UpdateCheckResult(
            current_version=current_version,
            latest=None,
            has_update=False,
            ignored=False,
            from_cache=from_cache,
            checked_at=checked_at,
            error=error,
        )
    newer = is_newer_version(current_version, latest.version)
    norm_ignored = normalize_version(ignore_version)
    ignored = bool(newer and norm_ignored and latest.version == norm_ignored)
    return UpdateCheckResult(
        current_version=current_version,
        latest=latest,
        has_update=bool(newer and not ignored),
        ignored=ignored,
        from_cache=from_cache,
        checked_at=checked_at,
        error=error,
    )


def check_for_updates(
    current_version: str = APP_VERSION,
    *,
    force: bool = False,
    timeout: float = 8.0,
    client: HttpClient | None = None,
    ignore_version: str = "",
    now: float | None = None,
    cache_path: Path | None = None,
) -> UpdateCheckResult:
    """Check GitHub Releases API (read-only) for a newer launcher version."""
    current_ts = time.time() if now is None else float(now)
    if not force:
        cached = read_update_cache(path=cache_path)
        if cached is not None:
            checked_at, cached_release = cached
            if 0 <= (current_ts - checked_at) < UPDATE_CACHE_TTL_SECONDS:
                return _build_result(
                    current_version,
                    cached_release,
                    checked_at=checked_at,
                    from_cache=True,
                    ignore_version=ignore_version,
                )

    http = client or HttpClient(
        allowed_hosts=UPDATE_HOSTS,
        strict_redirects=True,
        timeout=timeout,
        retries=0,
    )
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": f"MinecraftLauncher/{current_version}",
    }
    try:
        status, body = http.request_bytes(
            LATEST_RELEASE_API_URL,
            method="GET",
            headers=headers,
            max_size=MAX_RELEASE_JSON_BYTES,
        )
    except DownloadError as exc:
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
            error=f"检查更新失败：{exc}",
        )

    if status == 404:
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
            error="仓库暂未发布正式 Release。",
        )
    if status in (403, 429):
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
            error="GitHub API 请求频率受限，请稍后再试。",
        )
    if status != 200:
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
            error=f"GitHub API 返回异常状态码：HTTP {status}。",
        )

    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
            error="更新信息 JSON 解析失败。",
        )

    if not isinstance(data, dict):
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
            error="更新信息格式无效。",
        )

    if bool(data.get("draft")) or bool(data.get("prerelease")):
        write_update_cache(current_ts, None, path=cache_path)
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
        )

    release = _release_from_dict(data)
    if release is None:
        return _build_result(
            current_version,
            None,
            checked_at=current_ts,
            from_cache=False,
            error="最新发布版本号格式不受支持。",
        )

    write_update_cache(current_ts, release, path=cache_path)
    return _build_result(
        current_version,
        release,
        checked_at=current_ts,
        from_cache=False,
        ignore_version=ignore_version,
    )


def format_update_result(result: UpdateCheckResult) -> str:
    """Format an update check result for CLI output."""
    lines = [f"当前版本：{result.current_version}"]
    if result.error:
        lines.append(f"状态：{result.error}")
        lines.append(f"发布页面：{RELEASES_PAGE_URL}")
        return "\n".join(lines)
    if result.latest is None:
        lines.append("状态：暂无可用正式发布版本。")
        lines.append(f"发布页面：{RELEASES_PAGE_URL}")
        return "\n".join(lines)

    lines.append(f"最新版本：{result.latest.version} ({result.latest.tag_name})")
    if result.latest.published_at:
        lines.append(f"发布时间：{result.latest.published_at}")
    if result.has_update:
        lines.append("状态：发现新版本（仅只读提醒，请前往发布页手动下载）。")
    elif result.ignored:
        lines.append("状态：存在新版本，但已设置为跳过此版本。")
    else:
        lines.append("状态：当前已是最新版本。")
    lines.append(f"发布页面：{result.latest.html_url}")
    return "\n".join(lines)
