"""Recursive dependency resolver for Modrinth and CurseForge content installs.

Pure Python standard library only.  Supports up to 3 levels of recursion
(configurable 1–5), cycle prevention, node-count bounds, local sidecar
deduplication, and graceful degradation when a dependency lacks a compatible
version, download URL, or SHA-1 hash.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .installer import build_content_plan, read_content_sidecar
from .models import (
    ContentDependency,
    ContentError,
    ContentInstallPlan,
    ContentProject,
    ContentVersion,
    select_best_version,
)
from .sources import ContentSource

DEFAULT_DEP_REQUIRED_MODE = "auto"
VALID_DEP_REQUIRED_MODES: tuple[str, ...] = ("auto", "skip")

DEFAULT_DEP_OPTIONAL_MODE = "skip"
VALID_DEP_OPTIONAL_MODES: tuple[str, ...] = ("skip", "auto", "ask")

DEFAULT_DEP_MAX_DEPTH = 3
MIN_DEP_MAX_DEPTH = 1
MAX_DEP_MAX_DEPTH = 5
DEFAULT_DEP_MAX_NODES = 30
MAX_DEP_MAX_NODES = 100


def normalize_dep_required_mode(mode: object) -> str:
    text = str(mode or "").strip().lower()
    return text if text in VALID_DEP_REQUIRED_MODES else DEFAULT_DEP_REQUIRED_MODE


def normalize_dep_optional_mode(mode: object) -> str:
    text = str(mode or "").strip().lower()
    return text if text in VALID_DEP_OPTIONAL_MODES else DEFAULT_DEP_OPTIONAL_MODE


def clamp_dep_max_depth(depth: object) -> int:
    try:
        value = int(depth)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_DEP_MAX_DEPTH
    return max(MIN_DEP_MAX_DEPTH, min(MAX_DEP_MAX_DEPTH, value))


@dataclass(frozen=True)
class DependencyPolicy:
    """User preferences governing automatic content dependency resolution."""

    required_mode: str = DEFAULT_DEP_REQUIRED_MODE
    optional_mode: str = DEFAULT_DEP_OPTIONAL_MODE
    max_depth: int = DEFAULT_DEP_MAX_DEPTH
    max_nodes: int = DEFAULT_DEP_MAX_NODES

    def validated(self) -> "DependencyPolicy":
        try:
            nodes = int(self.max_nodes)
        except (TypeError, ValueError):
            nodes = DEFAULT_DEP_MAX_NODES
        nodes = max(1, min(MAX_DEP_MAX_NODES, nodes))
        return DependencyPolicy(
            required_mode=normalize_dep_required_mode(self.required_mode),
            optional_mode=normalize_dep_optional_mode(self.optional_mode),
            max_depth=clamp_dep_max_depth(self.max_depth),
            max_nodes=nodes,
        )


@dataclass
class ResolvedDependency:
    """One resolved required or optional dependency with candidate versions."""

    project_id: str
    dependency_type: str  # "required" | "optional"
    depth: int
    parent_project_id: str
    project: ContentProject | None = None
    selected_version: ContentVersion | None = None
    available_versions: tuple[ContentVersion, ...] = ()
    plan: ContentInstallPlan | None = None
    already_installed: bool = False
    installed_version: str = ""
    selected: bool = False
    error: str = ""

    @property
    def title(self) -> str:
        if self.project is not None and self.project.title:
            return self.project.title
        return self.project_id

    @property
    def installable(self) -> bool:
        return (
            self.plan is not None
            and not self.already_installed
            and not self.error
        )


@dataclass(frozen=True)
class IncompatibleNotice:
    """An incompatible dependency reported by the content source."""

    project_id: str
    title: str
    installed_locally: bool = False
    parent_project_id: str = ""


@dataclass
class DependencyResolutionResult:
    """Complete output of resolving dependencies for one root content item."""

    root_project: ContentProject
    root_version: ContentVersion
    root_plan: ContentInstallPlan | None = None
    dependencies: list[ResolvedDependency] = field(default_factory=list)
    incompatible: list[IncompatibleNotice] = field(default_factory=list)
    embedded_skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False

    @property
    def required_dependencies(self) -> list[ResolvedDependency]:
        return [item for item in self.dependencies if item.dependency_type == "required"]

    @property
    def optional_dependencies(self) -> list[ResolvedDependency]:
        return [item for item in self.dependencies if item.dependency_type == "optional"]

    @property
    def selected_dependencies(self) -> list[ResolvedDependency]:
        return [
            item
            for item in self.dependencies
            if item.selected and item.installable and item.plan is not None
        ]

    @property
    def has_askable_optional(self) -> bool:
        return any(
            item.dependency_type == "optional" and item.installable
            for item in self.dependencies
        )

    def auto_install_plans(self) -> list[ContentInstallPlan]:
        """Return validated plans for the root item plus selected dependencies."""
        plans: list[ContentInstallPlan] = []
        if self.root_plan is not None:
            plans.append(self.root_plan)
        for item in self.selected_dependencies:
            if item.plan is not None:
                plans.append(item.plan)
        return plans


def _installed_project_index(
    game_dir: Path, source_id: str
) -> dict[str, dict[str, Any]]:
    """Map installed project IDs to their sidecar record when the file still exists."""
    index: dict[str, dict[str, Any]] = {}
    for entry in read_content_sidecar(game_dir):
        pid = str(entry.get("project_id") or "").strip()
        if not pid:
            continue
        entry_source = str(entry.get("source") or "").strip().lower()
        if entry_source and source_id and entry_source != source_id.lower():
            continue
        rel_path = str(entry.get("path") or "").strip()
        if not rel_path or rel_path.endswith(".disabled"):
            continue
        candidate = Path(rel_path)
        if not candidate.is_absolute():
            candidate = Path(game_dir) / candidate
        try:
            if not candidate.is_file():
                continue
        except OSError:
            continue
        index[pid] = entry
    return index


def _dependency_content_type(
    project: ContentProject | None, fallback_type: str
) -> str:
    if project is not None and project.project_type in (
        "mod",
        "resourcepack",
        "shader",
        "datapack",
    ):
        return project.project_type
    return fallback_type


def build_dependency_plan(
    project: ContentProject,
    version: ContentVersion,
    game_dir: Path,
    content_type: str,
    *,
    target_dir: Path | None = None,
    world_dir: Path | None = None,
    overwrite: bool = False,
) -> tuple[ContentInstallPlan | None, str]:
    """Validate and build an install plan for one dependency version safely."""
    try:
        plan = build_content_plan(
            project,
            version,
            version.primary_file,
            game_dir,
            content_type,
            target_dir=target_dir,
            world_dir=world_dir,
            overwrite=overwrite,
        )
        return plan, ""
    except ContentError as exc:
        return None, str(exc)


def _version_matches_env(
    version: ContentVersion, game_version: str, loader: str
) -> bool:
    gv = game_version.strip()
    ld = loader.strip().lower()
    if gv and version.game_versions and gv not in version.game_versions:
        return False
    if ld and version.loaders and ld not in {item.lower() for item in version.loaders}:
        return False
    return True


def _resolve_versions_for_dep(
    source: ContentSource,
    dep: ContentDependency,
    *,
    game_version: str,
    loader: str,
) -> tuple[ContentVersion | None, list[ContentVersion]]:
    versions = source.versions(
        dep.project_id,
        game_version=game_version,
        loader=loader,
    )
    pinned: ContentVersion | None = None
    if dep.version_id:
        for item in versions:
            if item.id == dep.version_id:
                pinned = item
                break
        if pinned is None:
            try:
                fetched = source.version(dep.version_id)
            except ContentError:
                fetched = None
            if (
                fetched is not None
                and fetched.project_id == dep.project_id
                and _version_matches_env(fetched, game_version, loader)
            ):
                pinned = fetched
                versions = [pinned, *[v for v in versions if v.id != pinned.id]]

    chosen = pinned or select_best_version(
        versions,
        game_version=game_version or None,
        loader=loader or None,
        channel="release",
    )
    return chosen, versions


def _safe_fetch_project(
    source: ContentSource,
    project_id: str,
    fallback_title: str = "",
) -> ContentProject | None:
    try:
        return source.project(project_id)
    except ContentError:
        if fallback_title:
            return ContentProject(
                id=project_id,
                slug=project_id,
                title=fallback_title,
                description="",
                author="未知作者",
                project_type="mod",
                categories=(),
                downloads=0,
                follows=0,
                date_modified=None,
                source=source.id,
            )
        return None


def resolve_content_dependencies(
    source: ContentSource,
    root_project: ContentProject,
    root_version: ContentVersion,
    *,
    game_dir: Path,
    content_type: str,
    game_version: str = "",
    loader: str = "",
    target_dir: Path | None = None,
    world_dir: Path | None = None,
    policy: DependencyPolicy | None = None,
    include_optional_for_review: bool = False,
    root_overwrite: bool = False,
    logger: Callable[[str], None] | None = None,
) -> DependencyResolutionResult:
    """Recursively resolve required/optional dependencies for one content version.

    - Supports both Modrinth and CurseForge ``ContentSource`` implementations.
    - Traverses up to ``policy.max_depth`` levels (default 3) with cycle
      detection and a hard ``policy.max_nodes`` cap (default 30).
    - Skips ``embedded`` dependencies and projects already installed in
      ``.mc-launcher-content.json`` whose files still exist on disk.
    - Records ``incompatible`` entries as non-fatal notices/warnings.
    """
    log = logger or (lambda _msg: None)
    cfg = (policy or DependencyPolicy()).validated()

    root_plan: ContentInstallPlan | None = None
    warnings: list[str] = []
    if content_type != "modpack":
        root_plan, root_err = build_dependency_plan(
            root_project,
            root_version,
            game_dir,
            content_type,
            target_dir=target_dir,
            world_dir=world_dir,
            overwrite=root_overwrite,
        )
        if root_err:
            warnings.append(f"本体 {root_project.title} 校验失败：{root_err}")

    result = DependencyResolutionResult(
        root_project=root_project,
        root_version=root_version,
        root_plan=root_plan,
        warnings=warnings,
    )

    if content_type == "modpack":
        return result

    want_required = cfg.required_mode == "auto" or include_optional_for_review
    want_optional = (
        cfg.optional_mode in ("auto", "ask") or include_optional_for_review
    )

    installed_map = _installed_project_index(game_dir, source.id)
    # Effective game version / loader fallback when caller did not filter explicitly
    eff_game_ver = game_version.strip()
    if not eff_game_ver and len(root_version.game_versions) == 1:
        eff_game_ver = root_version.game_versions[0]
    eff_loader = loader.strip().lower()
    if not eff_loader and content_type == "mod" and len(root_version.loaders) == 1:
        eff_loader = root_version.loaders[0].lower()

    # Track visited/resolved projects by project_id; root is always visited.
    resolved_by_id: dict[str, ResolvedDependency] = {}
    incompatible_seen: set[str] = set()
    embedded_seen: set[str] = set()
    expanded_ids: set[str] = {root_project.id}
    depth_warning_added = False
    node_warning_added = False

    # Queue items: (parent_project_id, ContentDependency, depth, is_required_chain)
    queue: deque[tuple[str, ContentDependency, int, bool]] = deque()

    def _enqueue_children(
        parent_id: str,
        deps: tuple[ContentDependency, ...],
        next_depth: int,
        parent_is_required: bool,
    ) -> None:
        nonlocal depth_warning_added
        # Process required before optional so required takes precedence on shared deps
        ordered = sorted(
            deps,
            key=lambda d: 0 if d.dependency_type == "required" else 1,
        )
        for dep in ordered:
            dtype = dep.dependency_type
            if dtype == "embedded":
                if dep.project_id not in embedded_seen:
                    embedded_seen.add(dep.project_id)
                    result.embedded_skipped.append(dep.project_id)
                continue
            if dtype == "incompatible":
                if dep.project_id in incompatible_seen or dep.project_id == root_project.id:
                    continue
                incompatible_seen.add(dep.project_id)
                local_entry = installed_map.get(dep.project_id)
                incompat_title = (
                    str(local_entry.get("title") or "")
                    if local_entry
                    else dep.title
                )
                if not incompat_title:
                    proj = _safe_fetch_project(source, dep.project_id)
                    incompat_title = proj.title if proj is not None else dep.project_id
                notice = IncompatibleNotice(
                    project_id=dep.project_id,
                    title=incompat_title,
                    installed_locally=local_entry is not None,
                    parent_project_id=parent_id,
                )
                result.incompatible.append(notice)
                if notice.installed_locally:
                    result.warnings.append(
                        f"不兼容提醒：{notice.title} 与当前内容冲突，且本地已安装，请检查 mods 目录。"
                    )
                else:
                    result.warnings.append(
                        f"不兼容提醒：{notice.title} 与当前内容存在不兼容声明（不会自动下载）。"
                    )
                continue

            if dtype not in ("required", "optional"):
                continue
            if dtype == "required" and not want_required:
                continue
            if dtype == "optional" and not want_optional:
                continue
            if dep.project_id == root_project.id:
                continue

            effective_required = parent_is_required and dtype == "required"
            if next_depth > cfg.max_depth:
                result.truncated = True
                if not depth_warning_added:
                    depth_warning_added = True
                    result.warnings.append(
                        f"前置依赖层级超过上限（{cfg.max_depth} 层），已停止继续递归解析。"
                    )
                continue
            queue.append((parent_id, dep, next_depth, effective_required))

    _enqueue_children(root_project.id, root_version.dependencies, 1, True)

    while queue:
        parent_id, dep, depth, effective_required = queue.popleft()
        pid = dep.project_id

        existing = resolved_by_id.get(pid)
        if existing is not None:
            # Upgrade an optional dependency to required if reached via a required path
            if effective_required and existing.dependency_type != "required":
                existing.dependency_type = "required"
                existing.selected = (
                    cfg.required_mode == "auto" and existing.installable
                )
                if (
                    pid not in expanded_ids
                    and existing.selected_version is not None
                    and not existing.already_installed
                ):
                    expanded_ids.add(pid)
                    _enqueue_children(
                        pid, existing.selected_version.dependencies, depth + 1, True
                    )
            continue

        if len(resolved_by_id) >= cfg.max_nodes:
            result.truncated = True
            if not node_warning_added:
                node_warning_added = True
                result.warnings.append(
                    f"前置依赖数量达到单次上限（{cfg.max_nodes} 个），已停止继续解析。"
                )
            continue

        dep_type = "required" if effective_required else "optional"

        # 1. Check local installed sidecar first to skip redundant downloads/API calls
        local_entry = installed_map.get(pid)
        if local_entry is not None:
            local_title = str(local_entry.get("title") or dep.title or pid)
            local_ver = str(local_entry.get("version_number") or "")
            local_proj = ContentProject(
                id=pid,
                slug=str(local_entry.get("slug") or pid),
                title=local_title,
                description="",
                author="",
                project_type=str(local_entry.get("content_type") or content_type),
                categories=(),
                downloads=0,
                follows=0,
                date_modified=None,
                source=source.id,
            )
            entry_obj = ResolvedDependency(
                project_id=pid,
                dependency_type=dep_type,
                depth=depth,
                parent_project_id=parent_id,
                project=local_proj,
                already_installed=True,
                installed_version=local_ver,
                selected=False,
            )
            resolved_by_id[pid] = entry_obj
            result.dependencies.append(entry_obj)
            expanded_ids.add(pid)
            log(f"跳过已安装前置：{local_title}")
            continue

        # 2. Fetch project metadata & compatible versions from the source
        project_obj = _safe_fetch_project(source, pid, fallback_title=dep.title)
        display_name = project_obj.title if project_obj is not None else (dep.title or pid)

        try:
            chosen_ver, all_versions = _resolve_versions_for_dep(
                source,
                dep,
                game_version=eff_game_ver,
                loader=eff_loader,
            )
        except ContentError as exc:
            err_msg = f"无法查询前置 {display_name} 的版本：{exc}"
            entry_obj = ResolvedDependency(
                project_id=pid,
                dependency_type=dep_type,
                depth=depth,
                parent_project_id=parent_id,
                project=project_obj,
                error=err_msg,
                selected=False,
            )
            resolved_by_id[pid] = entry_obj
            result.dependencies.append(entry_obj)
            result.warnings.append(err_msg)
            continue

        if chosen_ver is None:
            env_hint = " / ".join(x for x in (eff_game_ver, eff_loader) if x) or "当前环境"
            err_msg = f"前置 {display_name} 没有匹配 {env_hint} 的兼容版本。"
            entry_obj = ResolvedDependency(
                project_id=pid,
                dependency_type=dep_type,
                depth=depth,
                parent_project_id=parent_id,
                project=project_obj,
                available_versions=tuple(all_versions),
                error=err_msg,
                selected=False,
            )
            resolved_by_id[pid] = entry_obj
            result.dependencies.append(entry_obj)
            result.warnings.append(err_msg)
            continue

        if project_obj is None:
            project_obj = ContentProject(
                id=pid,
                slug=pid,
                title=display_name,
                description="",
                author="未知作者",
                project_type=content_type,
                categories=(),
                downloads=0,
                follows=0,
                date_modified=None,
                source=source.id,
            )

        dep_ctype = _dependency_content_type(project_obj, content_type)
        dep_target = target_dir if dep_ctype == content_type else None
        plan, plan_err = build_dependency_plan(
            project_obj,
            chosen_ver,
            game_dir,
            dep_ctype,
            target_dir=dep_target,
            world_dir=world_dir if dep_ctype == "datapack" else None,
        )

        default_selected = False
        if plan is not None and not plan_err:
            if dep_type == "required":
                default_selected = cfg.required_mode == "auto"
            else:
                default_selected = cfg.optional_mode == "auto"

        entry_obj = ResolvedDependency(
            project_id=pid,
            dependency_type=dep_type,
            depth=depth,
            parent_project_id=parent_id,
            project=project_obj,
            selected_version=chosen_ver,
            available_versions=tuple(all_versions),
            plan=plan,
            already_installed=False,
            selected=default_selected,
            error=plan_err,
        )
        resolved_by_id[pid] = entry_obj
        result.dependencies.append(entry_obj)
        if plan_err:
            result.warnings.append(f"前置 {display_name} 无法自动下载：{plan_err}")
            continue

        # 3. Recurse into transitive dependencies (skip expanding unchecked optional trees)
        should_expand = (dep_type == "required") or (cfg.optional_mode == "auto")
        if should_expand and pid not in expanded_ids:
            expanded_ids.add(pid)
            _enqueue_children(
                pid, chosen_ver.dependencies, depth + 1, dep_type == "required"
            )

    return result
