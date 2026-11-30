"""Safe HTTPS thumbnail fetcher and bounded disk cache for content icons (0.11.0).

Pure Python standard library only.  Icons are validated against a dedicated
``ICON_HOSTS`` allow-list, size-capped at 2 MB, checked by binary magic bytes
(PNG / JPEG / WebP / GIF only; SVG and HTML are rejected), atomically written to
``%APPDATA%\\MinecraftLauncher\\cache\\icons\\``, and pruned by TTL + LRU caps.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path
from typing import Iterable

from .net import DownloadError, HttpClient, ICON_HOSTS, validate_url
from .safety import is_within
from .storage import cache_dir

MAX_ICON_BYTES = 2 * 1024 * 1024
MAX_ICON_CACHE_BYTES = 50 * 1024 * 1024
MAX_ICON_CACHE_FILES = 500
ICON_CACHE_TTL_SECONDS = 30 * 24 * 60 * 60
ICON_EXTENSIONS = ("png", "jpg", "webp", "gif")

_WRITE_LOCK = threading.Lock()
_PRUNE_INTERVAL_WRITES = 16
_writes_since_prune = 0


def icon_cache_dir() -> Path:
    """Return the per-user disk cache folder for content thumbnails."""
    return cache_dir() / "icons"


def validate_icon_url(
    url: str,
    *,
    allowed_hosts: Iterable[str] = ICON_HOSTS,
    check_dns: bool = True,
) -> str:
    """Validate that ``url`` is HTTPS on an explicit icon CDN host."""
    clean = str(url or "").strip()
    if not clean:
        raise DownloadError("图标 URL 为空。")
    return validate_url(clean, allowed_hosts, check_dns=check_dns)


def detect_image_format(data: bytes) -> str | None:
    """Identify safe raster image formats strictly via magic bytes."""
    if not data or len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def icon_cache_key(url: str) -> str:
    """Return a fixed-length hex key safe for filenames."""
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:32]


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink()
    except OSError:
        return True


def _safe_cache_child(root: Path, candidate: Path) -> bool:
    if _is_link(candidate):
        return False
    return is_within(root, candidate)


def get_cached_icon(
    url: str,
    *,
    cache_root: Path | None = None,
    ttl_seconds: int = ICON_CACHE_TTL_SECONDS,
    now: float | None = None,
) -> Path | None:
    """Return a valid, non-expired cached icon file if present."""
    clean = str(url or "").strip()
    if not clean:
        return None
    root = Path(cache_root) if cache_root is not None else icon_cache_dir()
    if not root.is_dir() or _is_link(root):
        return None
    key = icon_cache_key(clean)
    current = float(now) if now is not None else time.time()
    for ext in ICON_EXTENSIONS:
        candidate = root / f"{key}.{ext}"
        if not candidate.is_file() or not _safe_cache_child(root, candidate):
            continue
        try:
            stat_result = candidate.stat()
        except OSError:
            continue
        if stat_result.st_size <= 0 or stat_result.st_size > MAX_ICON_BYTES:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if ttl_seconds > 0 and (current - stat_result.st_mtime) > ttl_seconds:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        try:
            os.utime(candidate, (current, current))
        except OSError:
            pass
        return candidate
    return None


def prune_icon_cache(
    cache_root: Path | None = None,
    *,
    max_bytes: int = MAX_ICON_CACHE_BYTES,
    max_files: int = MAX_ICON_CACHE_FILES,
    ttl_seconds: int = ICON_CACHE_TTL_SECONDS,
    now: float | None = None,
) -> int:
    """Evict expired and least-recently-used cached icons to respect limits."""
    root = Path(cache_root) if cache_root is not None else icon_cache_dir()
    if not root.is_dir() or _is_link(root):
        return 0

    current = float(now) if now is not None else time.time()
    removed = 0
    survivors: list[tuple[float, int, Path]] = []

    try:
        entries = list(root.iterdir())
    except OSError:
        return 0

    for path in entries:
        if not _safe_cache_child(root, path):
            continue
        if path.suffix == ".tmp":
            try:
                if (current - path.stat().st_mtime) > 300:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                pass
            continue
        if not path.is_file():
            continue
        ext = path.suffix.lstrip(".").lower()
        if ext not in ICON_EXTENSIONS:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if ttl_seconds > 0 and (current - st.st_mtime) > ttl_seconds:
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
            continue
        survivors.append((st.st_mtime, st.st_size, path))

    total_bytes = sum(item[1] for item in survivors)
    count = len(survivors)
    if total_bytes <= max_bytes and count <= max_files:
        return removed

    # Oldest mtime first (LRU because hits touch mtime)
    survivors.sort(key=lambda item: item[0])
    for _mtime, size, path in survivors:
        if total_bytes <= max_bytes and count <= max_files:
            break
        try:
            path.unlink(missing_ok=True)
            total_bytes = max(0, total_bytes - size)
            count = max(0, count - 1)
            removed += 1
        except OSError:
            continue
    return removed


def fetch_icon(
    url: str,
    *,
    client: HttpClient | None = None,
    cache_root: Path | None = None,
    cancel: threading.Event | None = None,
    allowed_hosts: Iterable[str] = ICON_HOSTS,
    max_bytes: int = MAX_ICON_BYTES,
    ttl_seconds: int = ICON_CACHE_TTL_SECONDS,
    check_dns: bool = True,
) -> Path | None:
    """Validate, check disk cache, or safely download and cache an icon."""
    global _writes_since_prune

    if cancel is not None and cancel.is_set():
        return None
    validated = validate_icon_url(url, allowed_hosts=allowed_hosts, check_dns=check_dns)
    root = Path(cache_root) if cache_root is not None else icon_cache_dir()

    cached = get_cached_icon(validated, cache_root=root, ttl_seconds=ttl_seconds)
    if cached is not None:
        return cached

    if cancel is not None and cancel.is_set():
        return None

    http = client or HttpClient(
        allowed_hosts,
        strict_redirects=True,
        timeout=8.0,
        retries=0,
    )
    raw = http.read_bytes(validated, max_size=max_bytes)
    if cancel is not None and cancel.is_set():
        return None
    ext = detect_image_format(raw)
    if ext is None:
        return None

    key = icon_cache_key(validated)
    dest = root / f"{key}.{ext}"
    with _WRITE_LOCK:
        root.mkdir(parents=True, exist_ok=True)
        # Remove any previous format variant for the same URL
        for old_ext in ICON_EXTENSIONS:
            if old_ext != ext:
                try:
                    (root / f"{key}.{old_ext}").unlink(missing_ok=True)
                except OSError:
                    pass
        tmp = root / f"{key}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            tmp.write_bytes(raw)
            os.replace(tmp, dest)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        _writes_since_prune += 1
        if _writes_since_prune >= _PRUNE_INTERVAL_WRITES:
            _writes_since_prune = 0
            prune_icon_cache(root, ttl_seconds=ttl_seconds)
    return dest
