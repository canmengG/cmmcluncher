"""Download/install task queue with optional JSON persistence (0.6.0+).

The launcher used to allow exactly one download operation at a time.  This
module adds a small scheduler so several installs/content downloads can be
queued and run one after another (the default) or with a low concurrency cap.

Design notes:

* Every task owns a cancel event and a ``PauseToken``; the runner passes both
  to the existing download functions, which already know how to pause/resume
  and how to clean up cancelled partial files.
* Shared game folders (``libraries/``, ``assets/``, version JSON) can be
  touched by several queued jobs.  ``HttpClient.download_file`` serialises
  writes to the same destination path, and the UI defaults to one running task
  so version-JSON registration cannot race either.
* When ``state_path`` and ``runner_factory`` are supplied, unfinished tasks
  that carry a JSON-serialisable ``spec`` are atomically persisted to
  ``queue.json`` on state transitions and clean shutdown.  On restart, restored
  tasks start in ``paused`` state so the launcher never starts background
  downloads without explicit user action, and every spec is re-validated
  through the existing security builders before running.  Secrets such as
  Microsoft tokens or CurseForge API keys are never persisted.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from .content import (
    CONTENT_TYPES,
    ContentError,
    ContentFile,
    ContentInstallPlan,
    ContentProject,
    ContentVersion,
    SOURCE_MODRINTH,
    build_content_plan,
)
from .errors import LauncherError, VersionError
from .mirrors import DEFAULT_SOURCE_ID, get_source
from .modpack import ModpackInstancePlan
from .net import CONTENT_HOSTS, CancelledError, PauseToken, SpeedTracker, validate_url
from .safety import normalise_sha1, safe_component
from .storage import app_data_dir

TaskState = Literal[
    "queued",
    "running",
    "paused",
    "cancelling",
    "succeeded",
    "failed",
    "cancelled",
]
TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled"})
PERSISTABLE_STATES = frozenset({"queued", "running", "paused"})
VALID_LOADERS = frozenset({"vanilla", "fabric", "forge", "neoforge", "quilt"})

QUEUE_STATE_NAME = "queue.json"
QUEUE_STATE_SCHEMA = 1
MAX_QUEUE_STATE_BYTES = 4 * 1024 * 1024
MAX_PERSISTED_TASKS = 500
RESTORED_PAUSED_MESSAGE = "上次未完成（重启后已暂停，点击继续恢复）"

_STATE_LABELS = {
    "queued": "等待",
    "running": "下载中",
    "paused": "已暂停",
    "cancelling": "正在取消",
    "succeeded": "完成",
    "failed": "失败",
    "cancelled": "已取消",
}


def state_label(state: str) -> str:
    return _STATE_LABELS.get(state, state)


def queue_state_path() -> Path:
    """Return the default per-user path for persisted queue tasks."""
    return app_data_dir() / QUEUE_STATE_NAME


# ---------------------------------------------------------------------------
# JSON-serialisable task specs and safe reconstruction helpers
# ---------------------------------------------------------------------------


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, parsed))


def _iso_or_none(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _serialize_project(project: ContentProject) -> dict[str, Any]:
    return {
        "id": str(project.id),
        "slug": str(project.slug),
        "title": str(project.title),
        "description": str(project.description),
        "author": str(project.author),
        "project_type": str(project.project_type),
        "categories": [str(item) for item in project.categories],
        "downloads": int(project.downloads),
        "follows": int(project.follows),
        "date_modified": _iso_or_none(project.date_modified),
        "icon_url": str(project.icon_url),
        "page_url": str(project.page_url),
        "latest_version": str(project.latest_version),
        "source": str(project.source or SOURCE_MODRINTH),
    }


def _deserialize_project(data: Any) -> ContentProject:
    if not isinstance(data, dict):
        raise ValueError("缺少项目元数据。")
    categories = data.get("categories")
    cat_tuple = (
        tuple(str(item) for item in categories)
        if isinstance(categories, list)
        else ()
    )
    return ContentProject(
        id=str(data.get("id", "")),
        slug=str(data.get("slug", "")),
        title=str(data.get("title", "")),
        description=str(data.get("description", "")),
        author=str(data.get("author", "")),
        project_type=str(data.get("project_type", "")),
        categories=cat_tuple,
        downloads=_clamp_int(data.get("downloads"), 0, 10**12, 0),
        follows=_clamp_int(data.get("follows"), 0, 10**12, 0),
        date_modified=_parse_datetime(data.get("date_modified")),
        icon_url=str(data.get("icon_url", "")),
        page_url=str(data.get("page_url", "")),
        latest_version=str(data.get("latest_version", "")),
        source=str(data.get("source", SOURCE_MODRINTH) or SOURCE_MODRINTH),
    )


def _serialize_file(file: ContentFile) -> dict[str, Any]:
    return {
        "filename": str(file.filename),
        "url": str(file.url),
        "size": int(file.size),
        "sha1": str(file.sha1),
        "sha512": str(file.sha512),
        "primary": bool(file.primary),
    }


def _deserialize_file(data: Any) -> ContentFile:
    if not isinstance(data, dict):
        raise ValueError("缺少文件元数据。")
    return ContentFile(
        filename=str(data.get("filename", "")),
        url=str(data.get("url", "")),
        size=_clamp_int(data.get("size"), 0, 10**13, 0),
        sha1=str(data.get("sha1", "")),
        sha512=str(data.get("sha512", "")),
        primary=bool(data.get("primary", False)),
    )


def _serialize_version(version: ContentVersion) -> dict[str, Any]:
    return {
        "id": str(version.id),
        "project_id": str(version.project_id),
        "version_number": str(version.version_number),
        "name": str(version.name),
        "game_versions": [str(item) for item in version.game_versions],
        "loaders": [str(item) for item in version.loaders],
        "version_type": str(version.version_type),
        "date_published": _iso_or_none(version.date_published),
        "downloads": int(version.downloads),
        "source": str(version.source or SOURCE_MODRINTH),
    }


def _deserialize_version(data: Any, file: ContentFile) -> ContentVersion:
    if not isinstance(data, dict):
        raise ValueError("缺少版本元数据。")
    game_versions = data.get("game_versions")
    loaders = data.get("loaders")
    return ContentVersion(
        id=str(data.get("id", "")),
        project_id=str(data.get("project_id", "")),
        version_number=str(data.get("version_number", "")),
        name=str(data.get("name", "")),
        game_versions=(
            tuple(str(item) for item in game_versions)
            if isinstance(game_versions, list)
            else ()
        ),
        loaders=(
            tuple(str(item) for item in loaders)
            if isinstance(loaders, list)
            else ()
        ),
        version_type=str(data.get("version_type", "release")),
        date_published=_parse_datetime(data.get("date_published")),
        downloads=_clamp_int(data.get("downloads"), 0, 10**12, 0),
        files=(file,),
        source=str(data.get("source", SOURCE_MODRINTH) or SOURCE_MODRINTH),
    )


def install_task_spec(
    *,
    game_root: Path | str,
    source_id: str,
    version_id: str,
    loader: str = "vanilla",
    loader_version: str | None = None,
    loader_channel: str = "stable",
    java_path: Path | str | None = None,
    deep: bool = True,
    workers: int = 6,
    segments: int = 4,
) -> dict[str, Any]:
    """Create a persistable spec for a game/loader install task."""
    return {
        "game_root": str(game_root),
        "source_id": str(source_id or DEFAULT_SOURCE_ID),
        "version_id": str(version_id),
        "loader": str(loader or "vanilla"),
        "loader_version": str(loader_version) if loader_version else None,
        "loader_channel": str(loader_channel or "stable"),
        "java_path": str(java_path) if java_path else None,
        "deep": bool(deep),
        "workers": _clamp_int(workers, 1, 12, 6),
        "segments": _clamp_int(segments, 0, 8, 4),
    }


def validate_install_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalise a persisted game/loader install spec."""
    if not isinstance(spec, dict):
        raise ValueError("安装任务规格必须是对象。")
    game_root = str(spec.get("game_root", "")).strip()
    version_id = str(spec.get("version_id", "")).strip()
    if not game_root or not version_id:
        raise ValueError("安装任务缺少游戏目录或版本号。")
    try:
        safe_component(version_id, what="游戏版本 ID")
    except VersionError as exc:
        raise ValueError(str(exc)) from exc
    source_id = str(spec.get("source_id", DEFAULT_SOURCE_ID)).strip()
    try:
        get_source(source_id)
    except KeyError as exc:
        raise ValueError(f"未知下载源：{source_id}") from exc
    loader = str(spec.get("loader", "vanilla")).strip().lower()
    if loader not in VALID_LOADERS:
        raise ValueError(f"不支持的加载器类型：{loader}")
    raw_lv = spec.get("loader_version")
    loader_version = str(raw_lv).strip() if isinstance(raw_lv, str) and raw_lv.strip() else None
    if loader != "vanilla" and loader_version is not None:
        try:
            safe_component(loader_version, what="加载器版本")
        except VersionError as exc:
            raise ValueError(str(exc)) from exc
    raw_java = spec.get("java_path")
    java_path = str(raw_java).strip() if isinstance(raw_java, str) and raw_java.strip() else None
    return {
        "game_root": game_root,
        "source_id": source_id,
        "version_id": version_id,
        "loader": loader,
        "loader_version": loader_version,
        "loader_channel": str(spec.get("loader_channel", "stable") or "stable").strip(),
        "java_path": java_path,
        "deep": bool(spec.get("deep", True)),
        "workers": _clamp_int(spec.get("workers"), 1, 12, 6),
        "segments": _clamp_int(spec.get("segments"), 0, 8, 4),
    }


def content_task_spec(
    plan: ContentInstallPlan,
    *,
    segments: int = 4,
) -> dict[str, Any]:
    """Create a persistable spec for a single content download task."""
    world_dir = (
        str(plan.target_dir.parent) if plan.content_type == "datapack" else ""
    )
    return {
        "content_type": str(plan.content_type),
        "game_root": str(plan.game_root),
        "target_dir": str(plan.target_dir),
        "world_dir": world_dir,
        "overwrite": bool(plan.overwrite),
        "replace_path": str(plan.replace_path) if plan.replace_path else "",
        "segments": _clamp_int(segments, 0, 8, 4),
        "project": _serialize_project(plan.project),
        "version": _serialize_version(plan.version),
        "file": _serialize_file(plan.file),
    }


def rebuild_content_plan(spec: dict[str, Any]) -> tuple[ContentInstallPlan, int]:
    """Re-validate a persisted content spec via ``build_content_plan``."""
    if not isinstance(spec, dict):
        raise ValueError("内容任务规格必须是对象。")
    content_type = str(spec.get("content_type", "")).strip()
    if content_type not in CONTENT_TYPES:
        raise ValueError(f"未知内容类型：{content_type}")
    game_root_text = str(spec.get("game_root", "")).strip()
    target_text = str(spec.get("target_dir", "")).strip()
    if not game_root_text:
        raise ValueError("内容任务缺少游戏目录。")
    project = _deserialize_project(spec.get("project"))
    file = _deserialize_file(spec.get("file"))
    version = _deserialize_version(spec.get("version"), file)
    world_text = str(spec.get("world_dir", "")).strip()
    world_dir = Path(world_text) if world_text else None
    target_dir = Path(target_text) if target_text else None
    raw_replace = spec.get("replace_path")
    replace_path = (
        Path(raw_replace.strip())
        if isinstance(raw_replace, str) and raw_replace.strip()
        else None
    )
    plan = build_content_plan(
        project,
        version,
        file,
        Path(game_root_text),
        content_type,
        target_dir=target_dir,
        world_dir=world_dir,
        overwrite=bool(spec.get("overwrite", False)),
        replace_path=replace_path,
    )
    segments = _clamp_int(spec.get("segments"), 0, 8, 4)
    return plan, segments


def modpack_online_task_spec(
    project: ContentProject,
    version: ContentVersion,
    file: ContentFile,
    game_root: Path | str,
    *,
    source_id: str,
    java_path: Path | str | None = None,
    deep: bool = True,
    workers: int = 6,
    segments: int = 4,
) -> dict[str, Any]:
    """Create a persistable spec for an online modpack install task."""
    return {
        "mode": "online",
        "game_root": str(game_root),
        "source_id": str(source_id or DEFAULT_SOURCE_ID),
        "java_path": str(java_path) if java_path else None,
        "deep": bool(deep),
        "workers": _clamp_int(workers, 1, 12, 6),
        "segments": _clamp_int(segments, 0, 8, 4),
        "project": _serialize_project(project),
        "version": _serialize_version(version),
        "file": _serialize_file(file),
    }


def parse_modpack_online_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and reconstruct an online modpack task spec."""
    if not isinstance(spec, dict) or spec.get("mode") != "online":
        raise ValueError("在线整合包任务规格无效。")
    game_root_text = str(spec.get("game_root", "")).strip()
    if not game_root_text:
        raise ValueError("整合包任务缺少游戏目录。")
    source_id = str(spec.get("source_id", DEFAULT_SOURCE_ID)).strip()
    try:
        get_source(source_id)
    except KeyError as exc:
        raise ValueError(f"未知下载源：{source_id}") from exc
    project = _deserialize_project(spec.get("project"))
    file = _deserialize_file(spec.get("file"))
    version = _deserialize_version(spec.get("version"), file)
    if project.id and version.project_id and project.id != version.project_id:
        raise ContentError("整合包项目与版本不匹配。")
    if not file.url:
        raise ContentError("整合包缺少下载地址。")
    validate_url(file.url, CONTENT_HOSTS, check_dns=False)
    try:
        sha1 = normalise_sha1(file.sha1)
    except VersionError as exc:
        raise ContentError(str(exc)) from exc
    if not sha1:
        raise ContentError("整合包缺少 SHA-1，已拒绝恢复。")
    raw_java = spec.get("java_path")
    java_path = str(raw_java).strip() if isinstance(raw_java, str) and raw_java.strip() else None
    return {
        "mode": "online",
        "project": project,
        "version": version,
        "file": file,
        "game_root": Path(game_root_text),
        "source_id": source_id,
        "java_path": Path(java_path) if java_path else None,
        "deep": bool(spec.get("deep", True)),
        "workers": _clamp_int(spec.get("workers"), 1, 12, 6),
        "segments": _clamp_int(spec.get("segments"), 0, 8, 4),
    }


def modpack_archive_task_spec(
    plan: ModpackInstancePlan,
    *,
    source_id: str,
    java_path: Path | str | None = None,
    deep: bool = True,
    workers: int = 6,
    segments: int = 4,
) -> dict[str, Any]:
    """Create a persistable spec for a local modpack archive install task."""
    return {
        "mode": "archive",
        "archive_path": str(plan.index.archive),
        "game_root": str(plan.game_root),
        "instance_id": str(plan.instance_id),
        "overwrite": bool(plan.overwrite),
        "launch": bool(plan.launch),
        "source_id": str(source_id or DEFAULT_SOURCE_ID),
        "java_path": str(java_path) if java_path else None,
        "deep": bool(deep),
        "workers": _clamp_int(workers, 1, 12, 6),
        "segments": _clamp_int(segments, 0, 8, 4),
    }


def parse_modpack_archive_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate a local modpack archive task spec."""
    if not isinstance(spec, dict) or spec.get("mode") != "archive":
        raise ValueError("本地整合包任务规格无效。")
    archive_text = str(spec.get("archive_path", "")).strip()
    game_root_text = str(spec.get("game_root", "")).strip()
    if not archive_text or not game_root_text:
        raise ValueError("本地整合包任务缺少压缩包或游戏目录路径。")
    instance_id = str(spec.get("instance_id", "")).strip()
    if instance_id:
        try:
            safe_component(instance_id, what="整合包版本 ID", max_length=120)
        except VersionError as exc:
            raise ContentError(str(exc)) from exc
    source_id = str(spec.get("source_id", DEFAULT_SOURCE_ID)).strip()
    try:
        get_source(source_id)
    except KeyError as exc:
        raise ValueError(f"未知下载源：{source_id}") from exc
    raw_java = spec.get("java_path")
    java_path = str(raw_java).strip() if isinstance(raw_java, str) and raw_java.strip() else None
    return {
        "mode": "archive",
        "archive_path": Path(archive_text),
        "game_root": Path(game_root_text),
        "instance_id": instance_id,
        "overwrite": bool(spec.get("overwrite", False)),
        "launch": bool(spec.get("launch", True)),
        "source_id": source_id,
        "java_path": Path(java_path) if java_path else None,
        "deep": bool(spec.get("deep", True)),
        "workers": _clamp_int(spec.get("workers"), 1, 12, 6),
        "segments": _clamp_int(spec.get("segments"), 0, 8, 4),
    }


# ---------------------------------------------------------------------------
# Queue data structures
# ---------------------------------------------------------------------------


@dataclass
class TaskResult:
    message: str = ""
    detail: str = ""


@dataclass
class TaskSnapshot:
    id: int
    kind: str
    title: str
    detail: str
    state: str
    state_label: str
    done_bytes: int = 0
    total_bytes: int = 0
    files_done: int = 0
    files_total: int = 0
    speed_bps: float = 0.0
    eta_seconds: float | None = None
    message: str = ""
    error: str = ""
    created_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None

    @property
    def progress(self) -> float:
        if self.total_bytes > 0:
            return max(0.0, min(1.0, self.done_bytes / self.total_bytes))
        if self.files_total > 0:
            return max(0.0, min(1.0, self.files_done / self.files_total))
        return 0.0


class TaskContext:
    """The handle a task runner uses to report progress and observe control."""

    def __init__(self, task: "QueueTask", queue: "TaskQueue") -> None:
        self._task = task
        self._queue = queue

    @property
    def cancel(self) -> threading.Event:
        return self._task.cancel_event

    @property
    def pause(self) -> PauseToken:
        return self._task.pause_token

    def update(
        self,
        *,
        done_bytes: int | None = None,
        total_bytes: int | None = None,
        files_done: int | None = None,
        files_total: int | None = None,
        message: str | None = None,
    ) -> None:
        self._queue._update_task(
            self._task,
            done_bytes=done_bytes,
            total_bytes=total_bytes,
            files_done=files_done,
            files_total=files_total,
            message=message,
        )

    def log(self, message: str, _level: str = "info") -> None:
        self._queue._log_task(self._task, str(message))


class QueueTask:
    def __init__(
        self,
        task_id: int,
        kind: str,
        title: str,
        detail: str,
        runner: Callable[[TaskContext], TaskResult | str | None],
        *,
        spec: dict[str, Any] | None = None,
        initial_state: str = "queued",
        initial_message: str = "",
        created_at: float | None = None,
    ) -> None:
        self.id = task_id
        self.kind = kind
        self.title = title
        self.detail = detail
        self.runner = runner
        self.spec = copy.deepcopy(spec) if isinstance(spec, dict) else None
        self.state: str = "paused" if initial_state == "paused" else "queued"
        self.cancel_event = threading.Event()
        self.pause_token = PauseToken()
        self.done_bytes = 0
        self.total_bytes = 0
        self.files_done = 0
        self.files_total = 0
        self.speed_tracker = SpeedTracker()
        self.message = initial_message
        self.error = ""
        self.logs: list[str] = []
        self.created_at = float(created_at) if created_at is not None else time.time()
        self.started_at: float | None = None
        self.finished_at: float | None = None

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def started(self) -> bool:
        return self.started_at is not None

    def snapshot(self) -> TaskSnapshot:
        speed_bps = 0.0
        eta_seconds: float | None = None
        if self.state == "running":
            metrics = self.speed_tracker.sample(total_bytes=self.total_bytes)
            speed_bps = metrics.bytes_per_sec
            eta_seconds = metrics.eta_seconds
        return TaskSnapshot(
            id=self.id,
            kind=self.kind,
            title=self.title,
            detail=self.detail,
            state=self.state,
            state_label=state_label(self.state),
            done_bytes=self.done_bytes,
            total_bytes=self.total_bytes,
            files_done=self.files_done,
            files_total=self.files_total,
            speed_bps=speed_bps,
            eta_seconds=eta_seconds,
            message=self.message,
            error=self.error,
            created_at=self.created_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
        )


RunnerFactory = Callable[
    [str, dict[str, Any]],
    Callable[[TaskContext], TaskResult | str | None],
]


class TaskQueue:
    """Run queued download jobs with a configurable concurrency limit."""

    def __init__(
        self,
        *,
        max_concurrent: int = 1,
        on_change: Callable[[], None] | None = None,
        log_callback: Callable[[str, str], None] | None = None,
        state_path: Path | None = None,
        runner_factory: RunnerFactory | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._tasks: dict[int, QueueTask] = {}
        self._running: set[int] = set()
        self._threads: dict[int, threading.Thread] = {}
        self._next_id = 1
        self._max_concurrent = max(1, min(8, int(max_concurrent)))
        self._on_change = on_change
        self._log_callback = log_callback
        self._state_path = Path(state_path) if state_path is not None else None
        self._runner_factory = runner_factory
        self._restored_count = 0
        self._load_warnings: list[str] = []
        self._stopping = False
        self._preserve_on_stop = False
        self._last_notify = 0.0

        if self._state_path is not None:
            self._load_state()

        self._dispatcher = threading.Thread(
            target=self._dispatch_loop, daemon=True, name="download-queue"
        )
        self._dispatcher.start()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def max_concurrent(self) -> int:
        with self._lock:
            return self._max_concurrent

    @property
    def restored_count(self) -> int:
        with self._lock:
            return self._restored_count

    @property
    def load_warnings(self) -> list[str]:
        with self._lock:
            return list(self._load_warnings)

    def set_max_concurrent(self, value: int) -> int:
        with self._cond:
            self._max_concurrent = max(1, min(8, int(value)))
            self._cond.notify_all()
        return self._max_concurrent

    def add(
        self,
        kind: str,
        title: str,
        detail: str,
        runner: Callable[[TaskContext], TaskResult | str | None],
        *,
        spec: dict[str, Any] | None = None,
        initial_state: str = "queued",
        initial_message: str = "",
    ) -> TaskSnapshot:
        with self._cond:
            task = QueueTask(
                self._next_id,
                kind,
                title,
                detail,
                runner,
                spec=spec,
                initial_state=initial_state,
                initial_message=initial_message,
            )
            self._next_id += 1
            self._tasks[task.id] = task
            self._persist_locked()
            self._cond.notify_all()
            snapshot = task.snapshot()
        self._notify(force=True)
        return snapshot

    def snapshots(self) -> list[TaskSnapshot]:
        with self._lock:
            return [self._tasks[key].snapshot() for key in sorted(self._tasks)]

    def get(self, task_id: int) -> TaskSnapshot | None:
        with self._lock:
            task = self._tasks.get(int(task_id))
            return task.snapshot() if task is not None else None

    def pause(self, task_id: int) -> bool:
        with self._cond:
            task = self._tasks.get(int(task_id))
            if task is None or task.state in TERMINAL_STATES:
                return False
            if task.state == "queued":
                task.state = "paused"
                task.speed_tracker.pause()
                task.message = "已暂停（等待开始）"
            elif task.state == "running":
                task.pause_token.pause()
                task.state = "paused"
                task.speed_tracker.pause()
                task.message = "已暂停"
            else:
                return False
            self._persist_locked()
            self._cond.notify_all()
        self._notify(force=True)
        return True

    def resume(self, task_id: int) -> bool:
        with self._cond:
            task = self._tasks.get(int(task_id))
            if task is None or task.state != "paused":
                return False
            if not task.started:
                task.state = "queued"
                task.speed_tracker.reset()
                task.message = ""
            else:
                task.speed_tracker.reset()
                task.pause_token.resume()
                task.state = "running"
                task.message = "继续下载"
            self._persist_locked()
            self._cond.notify_all()
        self._notify(force=True)
        return True

    def resume_all(self) -> int:
        """Resume every paused task (restored or user-paused)."""
        resumed = 0
        with self._cond:
            for key in sorted(self._tasks):
                task = self._tasks[key]
                if task.state != "paused":
                    continue
                if not task.started:
                    task.state = "queued"
                    task.speed_tracker.reset()
                    task.message = ""
                else:
                    task.speed_tracker.reset()
                    task.pause_token.resume()
                    task.state = "running"
                    task.message = "继续下载"
                resumed += 1
            if resumed:
                self._persist_locked()
                self._cond.notify_all()
        if resumed:
            self._notify(force=True)
        return resumed

    def cancel(self, task_id: int) -> bool:
        with self._cond:
            task = self._tasks.get(int(task_id))
            if task is None or task.state in TERMINAL_STATES:
                return False
            task.speed_tracker.reset()
            if not task.started:
                task.state = "cancelled"
                task.finished_at = time.time()
                task.message = "已取消（未开始）"
            else:
                task.cancel_event.set()
                # Wake a paused runner so it can observe the cancellation.
                task.pause_token.resume()
                task.state = "cancelling"
                task.message = "正在取消…"
            self._persist_locked()
            self._cond.notify_all()
        self._notify(force=True)
        return True

    def remove(self, task_id: int) -> bool:
        with self._cond:
            task = self._tasks.get(int(task_id))
            if task is None:
                return False
            if task.state in TERMINAL_STATES or not task.started:
                self._tasks.pop(task.id, None)
                self._persist_locked()
                self._cond.notify_all()
                removed = True
            else:
                removed = False
        if removed:
            self._notify(force=True)
        return removed

    def clear_finished(self) -> int:
        with self._cond:
            finished = [
                key
                for key, task in self._tasks.items()
                if task.state in TERMINAL_STATES
            ]
            for key in finished:
                self._tasks.pop(key, None)
            if finished:
                self._persist_locked()
                self._cond.notify_all()
        if finished:
            self._notify(force=True)
        return len(finished)

    def stop(
        self,
        timeout: float = 5.0,
        cancel_running: bool = True,
        preserve_pending: bool = False,
    ) -> None:
        """Stop the dispatcher and optionally cancel/await running tasks.

        When ``preserve_pending=True`` and ``state_path`` is configured, all
        unfinished tasks (``queued`` / ``running`` / ``paused``) are persisted
        as ``paused`` *before* running worker threads are cancelled so they can
        be restored after a restart without leaking threads or subprocesses.
        """
        with self._cond:
            self._stopping = True
            if preserve_pending:
                self._preserve_on_stop = True
                self._persist_locked(for_shutdown=True)
                for task in self._tasks.values():
                    if task.state == "queued" and not task.started:
                        task.state = "paused"
                        task.message = RESTORED_PAUSED_MESSAGE
                    elif task.state in ("running", "paused") and task.started and cancel_running:
                        task.cancel_event.set()
                        task.pause_token.resume()
            else:
                for task in self._tasks.values():
                    if task.state in ("queued", "paused") and not task.started:
                        task.state = "cancelled"
                        task.finished_at = time.time()
                    elif task.state in ("running", "paused") and cancel_running:
                        task.cancel_event.set()
                        task.pause_token.resume()
                self._persist_locked()
            self._cond.notify_all()
        if cancel_running:
            deadline = time.monotonic() + max(0.0, timeout)
            with self._cond:
                while self._running and time.monotonic() < deadline:
                    self._cond.wait(0.1)
        self._notify(force=True)

    def shutdown(self, timeout: float = 5.0, *, preserve_pending: bool = False) -> None:
        self.stop(timeout=timeout, preserve_pending=preserve_pending)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load_state(self) -> None:
        path = self._state_path
        if path is None or not path.exists():
            return
        try:
            size = path.stat().st_size
        except OSError as exc:
            self._load_warnings.append(f"无法读取队列文件：{exc}")
            return
        if size > MAX_QUEUE_STATE_BYTES:
            self._load_warnings.append("队列状态文件过大，已忽略并从空队列启动。")
            return
        try:
            raw = path.read_text(encoding="utf-8-sig")
            data = json.loads(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._load_warnings.append(f"队列状态文件损坏，已忽略：{exc}")
            return
        if (
            not isinstance(data, dict)
            or data.get("schema") != QUEUE_STATE_SCHEMA
            or not isinstance(data.get("tasks"), list)
        ):
            self._load_warnings.append("队列状态文件格式不受支持，已忽略。")
            return
        if self._runner_factory is None:
            if data["tasks"]:
                self._load_warnings.append("未配置任务重建工厂，无法恢复历史队列。")
            return

        for entry in data["tasks"][:MAX_PERSISTED_TASKS]:
            if not isinstance(entry, dict):
                self._load_warnings.append("跳过格式错误的队列条目。")
                continue
            saved_state = str(entry.get("state", "paused"))
            if saved_state in TERMINAL_STATES or saved_state == "cancelling":
                continue
            kind = entry.get("kind")
            title = entry.get("title")
            detail = entry.get("detail", "")
            spec = entry.get("spec")
            if (
                not isinstance(kind, str)
                or not kind.strip()
                or not isinstance(title, str)
                or not isinstance(detail, str)
                or not isinstance(spec, dict)
            ):
                self._load_warnings.append("跳过字段不完整的队列条目。")
                continue
            try:
                runner = self._runner_factory(kind, copy.deepcopy(spec))
            except Exception as exc:  # noqa: BLE001 - isolate bad persisted task
                self._load_warnings.append(
                    f"跳过无效队列任务（{title or kind}）：{exc}"
                )
                continue
            created_raw = entry.get("created_at")
            created_at = (
                float(created_raw)
                if isinstance(created_raw, (int, float))
                else time.time()
            )
            task = QueueTask(
                self._next_id,
                kind.strip(),
                title,
                detail,
                runner,
                spec=spec,
                initial_state="paused",
                initial_message=RESTORED_PAUSED_MESSAGE,
                created_at=created_at,
            )
            self._next_id += 1
            self._tasks[task.id] = task
            self._restored_count += 1

    def _persist_locked(self, *, for_shutdown: bool = False) -> None:
        """Write unfinished persistable tasks atomically.  Caller holds ``_lock``."""
        path = self._state_path
        if path is None:
            return
        if self._preserve_on_stop and not for_shutdown:
            return
        records: list[dict[str, Any]] = []
        for key in sorted(self._tasks):
            task = self._tasks[key]
            if task.spec is None or task.state not in PERSISTABLE_STATES:
                continue
            records.append(
                {
                    "kind": task.kind,
                    "title": task.title,
                    "detail": task.detail,
                    "state": "paused" if for_shutdown else task.state,
                    "created_at": task.created_at,
                    "spec": task.spec,
                }
            )
            if len(records) >= MAX_PERSISTED_TASKS:
                break
        payload = {"schema": QUEUE_STATE_SCHEMA, "tasks": records}
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            callback = self._log_callback
            if callback is not None:
                try:
                    callback(f"保存下载队列状态失败：{exc}", "warning")
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------
    # Scheduler
    # ------------------------------------------------------------------

    def _dispatch_loop(self) -> None:
        while True:
            with self._cond:
                while (
                    not self._stopping
                    and len(self._running) >= self._max_concurrent
                ):
                    self._cond.wait(0.5)
                if self._stopping:
                    return
                task = next(
                    (
                        item
                        for item in self._tasks.values()
                        if item.state == "queued"
                    ),
                    None,
                )
                if task is None:
                    self._cond.wait(0.5)
                    continue
                task.state = "running"
                task.started_at = time.time()
                task.message = "开始"
                self._running.add(task.id)
                self._persist_locked()
                thread = threading.Thread(
                    target=self._run_task,
                    args=(task,),
                    daemon=True,
                    name=f"download-task-{task.id}",
                )
                self._threads[task.id] = thread
            thread.start()
            self._notify(force=True)

    def _run_task(self, task: QueueTask) -> None:
        try:
            result = task.runner(TaskContext(task, self))
            self._finish(task, "succeeded", result)
        except CancelledError:
            self._finish(task, "cancelled", TaskResult(message="已取消"))
        except BaseException as exc:  # noqa: BLE001 - keep the queue alive
            self._finish(task, "failed", TaskResult(message=str(exc)), error=str(exc))
        finally:
            with self._cond:
                self._running.discard(task.id)
                self._threads.pop(task.id, None)
                self._cond.notify_all()
            self._notify(force=True)

    def _finish(
        self,
        task: QueueTask,
        state: str,
        result: TaskResult | str | None,
        *,
        error: str = "",
    ) -> None:
        if isinstance(result, str):
            message = result
        elif result is not None:
            message = result.message
        else:
            message = ""
        with self._cond:
            task.state = state
            task.finished_at = time.time()
            task.error = error
            task.speed_tracker.reset()
            if message:
                task.message = message
            elif state == "succeeded":
                task.message = "完成"
            self._persist_locked()
            self._cond.notify_all()

    # ------------------------------------------------------------------
    # Progress / notifications
    # ------------------------------------------------------------------

    def _update_task(
        self,
        task: QueueTask,
        *,
        done_bytes: int | None = None,
        total_bytes: int | None = None,
        files_done: int | None = None,
        files_total: int | None = None,
        message: str | None = None,
    ) -> None:
        with self._lock:
            if done_bytes is not None:
                task.done_bytes = max(0, int(done_bytes))
            if total_bytes is not None:
                task.total_bytes = max(0, int(total_bytes))
            if files_done is not None:
                task.files_done = max(0, int(files_done))
            if files_total is not None:
                task.files_total = max(0, int(files_total))
            if message is not None:
                task.message = str(message)
            if task.state == "running" and (
                done_bytes is not None or total_bytes is not None
            ):
                task.speed_tracker.update(task.done_bytes, task.total_bytes)
        self._notify()

    def _log_task(self, task: QueueTask, message: str) -> None:
        clean = message.strip()
        if not clean:
            return
        with self._lock:
            task.logs.append(clean)
            if len(task.logs) > 50:
                del task.logs[:-50]
            task.message = clean
        callback = self._log_callback
        if callback is not None:
            try:
                callback(clean, "info")
            except Exception:  # noqa: BLE001 - logging must never break a job
                pass
        self._notify()

    def _notify(self, *, force: bool = False) -> None:
        callback = self._on_change
        if callback is None:
            return
        now = time.monotonic()
        if not force and now - self._last_notify < 0.15:
            return
        self._last_notify = now
        try:
            callback()
        except Exception:  # noqa: BLE001 - UI notification is best effort
            pass
