"""Search, filter, project/version inspection, and thumbnail mixin for ContentPage."""

from __future__ import annotations

import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox


from ...core.content import (
    ContentError,
    ContentProject,
    ContentSearchResult,
    ContentVersion,
    ModrinthSource,
    SOURCE_CURSEFORGE,
    SOURCE_MODRINTH,
    SORT_OPTIONS,
    content_instance_name,
    content_type_label,
    default_target_dir,
    get_content_source,
    list_worlds,
    read_content_sidecar,
    select_best_version,
    validate_world_dir,
)
from ...core.errors import LauncherError
from ...core.net import (
    human_size,
)
from ...core.paths import normalize_game_root, version_game_dir
from ...core.version import base_game_version
from ..dialogs.cf_key import CurseForgeKeyDialog
from ..icon_loader import _TYPE_LETTERS
from ..theme import (
    ACCENT,
    MUTED,
    RED,
    YELLOW,
)

TYPE_LABELS = {
    "mod": "Mod",
    "modpack": "整合包",
    "datapack": "数据包",
    "resourcepack": "资源包",
    "shader": "光影包",
}
TYPE_BY_LABEL = {label: key for key, label in TYPE_LABELS.items()}
SOURCE_BY_LABEL = {"Modrinth": "modrinth", "CurseForge": "curseforge"}
LOADER_BY_LABEL = {
    "全部": "",
    "Fabric": "fabric",
    "Forge": "forge",
    "NeoForge": "neoforge",
    "Quilt": "quilt",
}
SORT_BY_LABEL = {label: key for key, label in SORT_OPTIONS}
ALL = "全部"



class ContentBrowserMixin:
    """Search debounce, tags/categories, version selection, and icon helpers."""

    def _set_detail_icon(self, project: ContentProject | None) -> None:
        if not hasattr(self, "detail_icon_label"):
            return
        content_type = project.project_type if project is not None else self._type_id()
        img = None
        if project is not None and project.icon_url:
            img = self._icon_loader.get_detail_image(project.icon_url)
        if img is None:
            img = self._icon_loader.placeholder_detail_image(content_type)
        self._detail_icon_image = img
        if img is not None:
            self.detail_icon_label.configure(image=img, text="")
        else:
            letter = _TYPE_LETTERS.get(content_type, "?")
            self.detail_icon_label.configure(image="", text=letter)

    def _on_icon_loaded(
        self,
        generation: int,
        iid: str,
        project_id: str,
        url: str,
        pil_small,
        pil_large,
    ) -> None:
        if self._closed or generation != self._search_gen:
            return
        if self.tree.exists(iid):
            photo = self._icon_loader.make_tree_image(url, pil_small)
            if photo is not None:
                self._tree_images[iid] = photo
                self._tree_placeholder_iids.discard(iid)
                self.tree.item(iid, image=photo)
        if (
            self._selected_project is not None
            and self._selected_project.id == project_id
        ):
            detail_img = self._icon_loader.make_detail_image(url, pil_large)
            if detail_img is not None:
                self._detail_icon_image = detail_img
                self.detail_icon_label.configure(image=detail_img, text="")


    # ------------------------------------------------------------------
    # Context / filters
    # ------------------------------------------------------------------

    def _type_id(self) -> str:
        return TYPE_BY_LABEL.get(self.type_var.get(), "mod")

    def _source_id(self) -> str:
        return SOURCE_BY_LABEL.get(self.source_var.get(), SOURCE_MODRINTH)

    def _game_version_filter(self) -> str:
        value = self.game_version_var.get().strip()
        return "" if value in ("", ALL) else value

    def _loader_filter(self) -> str:
        return LOADER_BY_LABEL.get(self.loader_var.get(), "")

    def _game_dir(self) -> Path:
        text = self.app.game_dir_var.get().strip()
        if not text:
            raise ContentError("请先在“启动游戏”页选择游戏目录。")
        root = normalize_game_root(text)
        if self.app.isolation_var.get() and self.app.selected_version is not None:
            return version_game_dir(self.app.selected_version)
        return root.root

    def _game_root_dir(self) -> Path:
        text = self.app.game_dir_var.get().strip()
        if not text:
            raise ContentError("请先在“启动游戏”页选择游戏目录。")
        return normalize_game_root(text).root

    def _world_path(self) -> Path:
        name = self.world_var.get()
        path = self._world_map.get(name)
        if path is None:
            raise ContentError("安装数据包前必须选择世界文件夹（包含 level.dat）。")
        return validate_world_dir(path)

    def _target_dir(self) -> Path:
        content_type = self._type_id()
        game_dir = self._game_dir()
        if content_type == "datapack":
            return self._world_path() / "datapacks"
        if content_type == "modpack":
            return self._game_root_dir() / "versions"
        if self._target_override is not None:
            return self._target_override
        return default_target_dir(game_dir, content_type)

    def _target_text(self) -> str:
        try:
            content_type = self._type_id()
            if content_type == "modpack":
                project = self._selected_project
                version = self._selected_version
                root = self._game_root_dir()
                if project is None or version is None:
                    return str(root / "versions" / "<项目>-<版本>")
                name = content_instance_name(project.slug, version.version_number)
                return str(root / "versions" / name)
            return str(self._target_dir())
        except LauncherError as exc:
            return f"（{exc}）"

    def _update_target_text(self) -> None:
        self.target_var.set(self._target_text())

    def _refresh_installed(self) -> None:
        try:
            game_dir = self._game_dir()
        except LauncherError:
            self._installed_ids = set()
            return
        self._installed_ids = {
            str(entry.get("project_id"))
            for entry in read_content_sidecar(game_dir)
            if entry.get("project_id")
        }

    def _refresh_worlds(self) -> None:
        try:
            game_dir = self._game_dir()
            worlds = list_worlds(game_dir)
        except LauncherError:
            worlds = []
        self._world_map = {item.name: item.path for item in worlds}
        values = [item.name for item in worlds] or ["（没有找到世界）"]
        self.world_combo.configure(values=values)
        if self.world_var.get() not in self._world_map:
            self.world_var.set(values[0])

    def refresh_context(self) -> None:
        if self._closed:
            return
        if not self._version_autoset and self.app.selected_version is not None:
            if self.game_version_var.get() in ("", ALL):
                game_version = self.app.selected_version.version_id
                if self.app.root_info is not None:
                    game_version = base_game_version(
                        self.app.root_info, self.app.selected_version
                    )
                self.game_version_var.set(game_version)
                self._version_autoset = True
        self._refresh_installed()
        self._refresh_worlds()
        self._update_target_text()
        self._update_install_state()
        if hasattr(self, "installed_panel") and self.mode_var.get() == "已安装管理":
            self.installed_panel.refresh_context()

    def _initial_refresh(self) -> None:
        self.refresh_context()
        self._sync_type_controls()
        self._ensure_tags()
        self._ensure_categories()
        self._update_hint()

    def _on_query_key(self, event) -> None:
        if event.keysym in ("Return", "Escape", "Up", "Down", "Tab"):
            return
        self._schedule_search(350)

    def _on_search_enter(self, _event=None) -> str:
        if self._search_after is not None:
            try:
                self.after_cancel(self._search_after)
            except tk.TclError:
                pass
            self._search_after = None
        self._search()
        return "break"

    def _schedule_search(self, delay: int = 350) -> None:
        if self._closed:
            return
        if self._search_after is not None:
            try:
                self.after_cancel(self._search_after)
            except tk.TclError:
                pass
        self._search_after = self.after(delay, self._search)

    def _sync_type_controls(self) -> None:
        content_type = self._type_id()
        if content_type in ("mod", "modpack"):
            values = ["全部", "Fabric", "Forge", "NeoForge", "Quilt"]
            self.loader_combo.configure(values=values, state="readonly")
            if self.loader_var.get() not in values:
                self.loader_var.set("全部")
        elif content_type == "datapack":
            self.loader_combo.configure(values=["datapack（固定）"], state="disabled")
            self.loader_var.set("datapack（固定）")
        else:
            self.loader_combo.configure(values=["不适用"], state="disabled")
            self.loader_var.set("不适用")
        if content_type == "datapack":
            self.world_label.grid()
            self.world_combo.grid()
            self.world_browse_button.grid()
            self._refresh_worlds()
        else:
            self.world_label.grid_remove()
            self.world_combo.grid_remove()
            self.world_browse_button.grid_remove()
        self.browse_target_button.configure(
            state="disabled" if content_type in ("modpack", "datapack") else "normal"
        )
        self._update_target_text()
        self._update_install_state()

    def _on_type_change(self, _event=None) -> None:
        self._target_override = None
        self._sync_type_controls()
        self._update_hint()
        self._ensure_categories()
        self._schedule_search(60)

    def _on_source_change(self, _event=None) -> None:
        self._update_hint()
        self._ensure_tags()
        self._ensure_categories()
        self._schedule_search(60)

    def _on_world_change(self, _event=None) -> None:
        self._update_target_text()
        self._update_install_state()

    def on_tab_shown(self) -> None:
        """Called by the main window when this page becomes visible."""
        self.refresh_context()

    def _update_hint(self) -> None:
        source_id = self._source_id()
        content_type = self._type_id()
        if source_id == SOURCE_CURSEFORGE:
            key = str(self.app._config.get("curseforge_api_key", "")).strip()
            if key:
                source_hint = "CurseForge 已配置 API Key；下载链接可能由作者禁止第三方分发。"
            else:
                source_hint = "CurseForge 需要 API Key（本机保存）；不配置时请使用 Modrinth。"
        else:
            source_hint = "Modrinth 公共 API，无需 Key；搜索在服务端按类型/版本/加载器筛选。"
        type_hints = {
            "mod": "Mod 安装到 mods/；需要与游戏版本和加载器匹配。",
            "modpack": "整合包安装为隔离版本：自动安装游戏 + 加载器，也可从本地 .mrpack/CurseForge ZIP 安装。",
            "datapack": "数据包安装到所选世界的 datapacks/；请先选择包含 level.dat 的世界。",
            "resourcepack": "资源包安装到 resourcepacks/。",
            "shader": "光影包安装到 shaderpacks/（通常还需要 Iris/OptiFine）。",
        }
        self.hint_var.set(f"{source_hint}  {type_hints.get(content_type, '')}")

    # ------------------------------------------------------------------
    # Sources, tags, categories
    # ------------------------------------------------------------------

    def _source(self):
        source_id = self._source_id()
        key = str(self.app._config.get("curseforge_api_key", "")).strip()
        cache_key = (source_id, key)
        if cache_key not in self._sources:
            try:
                self._sources[cache_key] = get_content_source(
                    source_id,
                    api_key=key,
                    logger=self._thread_log,
                    segments=self.app._segments_value(),
                )
            except LauncherError as exc:
                raise ContentError(str(exc)) from exc
        return self._sources[cache_key]

    def _ensure_tags(self) -> None:
        source_id = self._source_id()
        if source_id in self._tags_loaded or source_id in self._tags_loading:
            return
        if source_id == SOURCE_CURSEFORGE and not str(
            self.app._config.get("curseforge_api_key", "")
        ).strip():
            return
        try:
            source = self._source()
        except LauncherError as exc:
            self._log(str(exc), "warning")
            return
        self._tags_loading.add(source_id)

        def worker() -> None:
            try:
                versions = source.game_versions()
            except Exception as exc:  # noqa: BLE001
                self._post("tags_failed", source_id, str(exc))
            else:
                self._post("tags_done", source_id, versions)

        threading.Thread(target=worker, daemon=True, name="content-tags").start()

    def _on_tags_done(self, source_id: str, versions) -> None:
        self._tags_loading.discard(source_id)
        self._tags_loaded.add(source_id)
        self._game_versions[source_id] = list(versions)
        if source_id != self._source_id():
            return
        values = [ALL] + [item.version for item in versions]
        current = self.game_version_var.get()
        self.game_version_combo.configure(values=values)
        if current not in values:
            self.game_version_var.set(ALL)
        self._log(f"已加载 {len(versions)} 个游戏版本供筛选。", "muted")

    def _on_tags_failed(self, source_id: str, message: str) -> None:
        self._tags_loading.discard(source_id)
        self._log(f"游戏版本列表加载失败：{message}", "warning")

    def _ensure_categories(self) -> None:
        source_id = self._source_id()
        content_type = self._type_id()
        key = (source_id, content_type)
        if key in self._category_loaded or key in self._category_loading:
            return
        if source_id == SOURCE_CURSEFORGE and not str(
            self.app._config.get("curseforge_api_key", "")
        ).strip():
            return
        try:
            source = self._source()
        except LauncherError as exc:
            self._log(str(exc), "warning")
            return
        self._category_loading.add(key)

        def worker() -> None:
            try:
                categories = source.categories(content_type)
            except Exception as exc:  # noqa: BLE001
                self._post("categories_failed", key, str(exc))
            else:
                self._post("categories_done", key, categories)

        threading.Thread(
            target=worker, daemon=True, name="content-categories"
        ).start()

    def _on_categories_done(self, key, categories) -> None:
        self._category_loading.discard(key)
        self._category_loaded.add(key)
        self._category_cache[key] = list(categories)
        if key != (self._source_id(), self._type_id()):
            return
        values = [ALL] + [item.name for item in categories]
        self.category_combo.configure(values=values)
        if self.category_var.get() not in values:
            self.category_var.set(ALL)

    def _on_categories_failed(self, key, message: str) -> None:
        self._category_loading.discard(key)
        self._log(f"分类列表加载失败：{message}", "warning")

    def _configure_key(self) -> None:
        current = str(self.app._config.get("curseforge_api_key", ""))
        dialog = CurseForgeKeyDialog(self, current, font_family=self.font)
        try:
            self.wait_window(dialog)
        except tk.TclError:
            return
        if dialog.result is None:
            return
        self.app._config["curseforge_api_key"] = dialog.result
        try:
            self.app._save_config()
        except Exception:
            pass
        self._sources = {
            key: value for key, value in self._sources.items() if key[0] != SOURCE_CURSEFORGE
        }
        self._tags_loaded.discard(SOURCE_CURSEFORGE)
        self._tags_loading.discard(SOURCE_CURSEFORGE)
        self._category_loaded = {
            key for key in self._category_loaded if key[0] != SOURCE_CURSEFORGE
        }
        self._category_loading = {
            key for key in self._category_loading if key[0] != SOURCE_CURSEFORGE
        }
        if dialog.result:
            self._log("CurseForge API Key 已保存到本机配置。", "success")
        else:
            self._log("已清空 CurseForge API Key。", "warning")
        self._update_hint()
        self._ensure_tags()
        self._ensure_categories()

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def _search(self) -> None:
        self._search_after = None
        if self._closed or self._busy:
            return
        source_id = self._source_id()
        key = str(self.app._config.get("curseforge_api_key", "")).strip()
        if source_id == SOURCE_CURSEFORGE and not key:
            self._status_label_update("CurseForge 需要 API Key", YELLOW)
            if messagebox.askyesno(
                "需要 CurseForge API Key",
                "CurseForge 需要 API Key 才能搜索和下载。\n"
                "是否现在配置？不配置时仍可使用 Modrinth。",
                parent=self,
            ):
                self._configure_key()
            return
        try:
            source = self._source()
        except LauncherError as exc:
            self._show_error("内容来源不可用", str(exc))
            return
        self._search_gen += 1
        generation = self._search_gen
        self._set_busy(True, "正在搜索…")
        self.result_count_var.set("搜索结果（加载中…）")
        query = self.query_var.get().strip()
        content_type = self._type_id()
        game_version = self._game_version_filter()
        loader = self._loader_filter()
        category = self.category_var.get()
        if category == ALL:
            category = ""
        sort = SORT_BY_LABEL.get(self.sort_var.get(), "relevance")

        def worker() -> None:
            try:
                result = source.search(
                    query,
                    content_type,
                    game_version=game_version,
                    loader=loader,
                    category=category,
                    sort=sort,
                    offset=0,
                    limit=40,
                )
            except Exception as exc:  # noqa: BLE001
                self._post("search_failed", generation, str(exc))
            else:
                self._post("search_done", generation, result)

        threading.Thread(target=worker, daemon=True, name="content-search").start()

    def _on_search_done(self, generation: int, result: ContentSearchResult) -> None:
        if generation != self._search_gen:
            return
        self._projects = list(result.projects)
        self._project_map = {}
        self._tree_images = {}
        self._tree_placeholder_iids = set()
        self._selected_project = None
        self._selected_version = None
        self._versions = []
        self._shown_versions = []
        self._version_labels = []
        self.tree.delete(*self.tree.get_children())
        content_type = self._type_id()
        placeholder_tree = self._icon_loader.placeholder_tree_image(content_type)
        for index, project in enumerate(result.projects):
            iid = f"p{index}"
            installed = "已安装" if project.id in self._installed_ids else ""
            values = (
                project.author[:40],
                content_type_label(content_type),
                project.category_text[:80],
                f"{project.downloads:,}",
                project.date_text,
                installed,
            )
            cached_thumb = (
                self._icon_loader.get_tree_image(project.icon_url)
                if project.icon_url
                else None
            )
            row_img = cached_thumb or placeholder_tree
            self._tree_images[iid] = row_img
            if cached_thumb is None:
                self._tree_placeholder_iids.add(iid)
            self.tree.insert(
                "",
                "end",
                iid=iid,
                text=project.title[:100],
                image=row_img,
                values=values,
                tags=("installed",) if installed else (),
            )
            self._project_map[iid] = project
            if cached_thumb is None and project.icon_url:
                self._icon_loader.request(
                    project.icon_url,
                    lambda url, small, large, gen=generation, row=iid, pid=project.id: self._post(
                        "icon_loaded", gen, row, pid, url, small, large
                    ),
                )
        self.result_count_var.set(
            f"搜索结果：共 {result.total:,} 个，显示 {len(result.projects)} 个"
        )
        self._status_label_update(
            f"搜索完成：{len(result.projects)} 个结果" if result.projects else "没有找到匹配内容",
            MUTED,
        )
        self.progress_bar.set(0)
        self.progress_var.set("")
        self._set_busy(False)
        if result.projects:
            self._log(
                f"搜索“{self.query_var.get().strip() or '（空）'}”："
                f"{result.total:,} 个结果，显示 {len(result.projects)} 个。",
                "success",
            )
            first = self.tree.get_children()
            if first:
                self.tree.selection_set(first[0])
                self._on_project_select()
        else:
            self._log("没有找到匹配内容；可尝试清空筛选、切换来源或更换关键词。", "warning")
            self._selected_project = None
            self._selected_version = None
            self._set_detail_icon(None)
            self.title_var.set("没有匹配内容")
            self.desc_var.set("尝试清空分类/版本/加载器筛选，或切换来源。")
            self.meta_var.set("")
            self.deps_var.set("")
            self.version_combo.configure(values=[""], state="disabled")
            self.version_var.set("")
            self._update_install_state()

    def _on_search_failed(self, generation: int, message: str) -> None:
        if generation != self._search_gen:
            return
        self._set_busy(False)
        self.result_count_var.set("搜索失败")
        self._status_label_update("搜索失败", RED)
        self._log(f"搜索失败：{message}", "error")
        self._show_error(
            "内容搜索失败",
            f"{message}\n\n可尝试：切换来源、清空筛选、检查网络，或稍后重试。",
        )

    # ------------------------------------------------------------------
    # Project / versions
    # ------------------------------------------------------------------

    def _on_project_select(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        project = self._project_map.get(selection[0])
        if project is None:
            return
        if self._selected_project is not None and self._selected_project.id == project.id:
            return
        self._selected_project = project
        self._selected_version = None
        self._versions = []
        self._shown_versions = []
        self._version_labels = []
        self._set_detail_icon(project)
        if project.icon_url and self._icon_loader.get_detail_image(project.icon_url) is None:
            self._icon_loader.request(
                project.icon_url,
                lambda url, small, large, gen=self._search_gen, row=selection[0], pid=project.id: self._post(
                    "icon_loaded", gen, row, pid, url, small, large
                ),
            )
        self.title_var.set(project.title)
        self.desc_var.set(project.description or "（无简介）")
        self.meta_var.set(
            f"{content_type_label(self._type_id())} · 作者 {project.author} · "
            f"分类 {project.category_text or '—'} · 下载 {project.downloads:,} · "
            f"更新 {project.date_text}"
        )
        self.deps_var.set("")
        self.version_combo.configure(values=[""], state="disabled")
        self.version_var.set("")
        self.link_button.configure(state="normal")
        self.copy_link_button.configure(state="normal")
        self._target_override = None
        self._update_target_text()
        self._update_install_state()
        self._load_versions(project)

    def _on_project_open(self, _event=None) -> None:
        project = self._selected_project
        if project is not None and project.page_url:
            webbrowser.open(project.page_url)

    def _open_project_page(self) -> None:
        project = self._selected_project
        if project and project.page_url:
            webbrowser.open(project.page_url)

    def _copy_project_link(self) -> None:
        project = self._selected_project
        if project and project.page_url:
            self.clipboard_clear()
            self.clipboard_append(project.page_url)
            self._status_label_update("项目链接已复制", ACCENT)

    def _load_versions(self, project: ContentProject) -> None:
        try:
            source = self._source()
        except LauncherError as exc:
            self._show_error("内容来源不可用", str(exc))
            return
        self._version_gen += 1
        generation = self._version_gen
        game_version = self._game_version_filter()
        loader = self._loader_filter()
        self._set_busy(True, "正在获取版本列表…")

        def worker() -> None:
            try:
                versions = source.versions(
                    project.id, game_version=game_version, loader=loader
                )
            except Exception as exc:  # noqa: BLE001
                self._post("versions_failed", generation, str(exc))
            else:
                self._post("versions_done", generation, project.id, versions)

        threading.Thread(target=worker, daemon=True, name="content-versions").start()

    def _on_versions_done(self, generation: int, project_id: str, versions) -> None:
        if generation != self._version_gen:
            return
        if self._selected_project is None or self._selected_project.id != project_id:
            return
        self._set_busy(False)
        self._versions = list(versions)
        if not self._versions:
            self._shown_versions = []
            self._version_labels = []
            self.version_combo.configure(values=[""], state="disabled")
            self.version_var.set("")
            self._selected_version = None
            self._status_label_update("没有匹配的版本", YELLOW)
            self.meta_var.set(
                "该游戏版本/加载器下没有可用版本；可清空筛选或切换版本。"
            )
            self.deps_var.set("")
            self._update_install_state()
            return
        shown = self._versions[:300]
        labels = [self._version_label(item) for item in shown]
        self._shown_versions = shown
        self._version_labels = labels
        self.version_combo.configure(values=labels, state="readonly")
        best = select_best_version(
            self._versions,
            game_version=self._game_version_filter() or None,
            loader=self._loader_filter() or None,
        )
        index = 0
        if best is not None:
            try:
                index = self._versions.index(best)
            except ValueError:
                index = 0
        if index >= len(shown):
            index = 0
        self.version_var.set(labels[index])
        self._selected_version = shown[index] if shown else None
        self._status_label_update(
            f"共 {len(self._versions)} 个版本"
            + (f"，仅显示最新 {len(shown)} 个" if len(shown) < len(self._versions) else ""),
            MUTED,
        )
        self._log(
            f"{self._selected_project.title}：{len(self._versions)} 个版本。",
            "muted",
        )
        self._update_version_detail()
        self._load_dependency_titles(generation, self._selected_version)

    def _on_versions_failed(self, generation: int, message: str) -> None:
        if generation != self._version_gen:
            return
        self._set_busy(False)
        self._status_label_update("版本列表获取失败", RED)
        self._log(f"版本列表获取失败：{message}", "error")
        self._show_error("版本列表获取失败", message)

    def _version_label(self, version: ContentVersion) -> str:
        return (
            f"{version.version_number}  [{version.type_label}]  "
            f"{version.game_version_text}  {version.loader_text}  {version.date_text}"
        )

    def _on_version_change(self, selected: str | None = None) -> None:
        label = selected if selected is not None else self.version_var.get()
        try:
            index = self._version_labels.index(label)
        except ValueError:
            return
        if 0 <= index < len(self._shown_versions):
            self._selected_version = self._shown_versions[index]
            self._update_version_detail()
            self._load_dependency_titles(self._version_gen, self._selected_version)

    def _update_version_detail(self) -> None:
        version = self._selected_version
        if version is None:
            self.meta_var.set("")
            self.deps_var.set("")
            self._update_install_state()
            return
        file = version.primary_file
        if file is None:
            self.meta_var.set("该版本没有可下载文件。")
        else:
            sha = f"{file.sha1[:12]}…" if file.sha1 else "缺失"
            self.meta_var.set(
                f"文件 {file.filename} · {human_size(file.size)} · "
                f"下载 {version.downloads:,} · 发布 {version.date_text} · "
                f"SHA-1 {sha}"
            )
        self._update_deps_label(version)
        self._update_target_text()
        self._update_install_state()

    def _update_deps_label(self, version: ContentVersion) -> None:
        if not version.dependencies:
            self.deps_var.set("")
            self.deps_label.grid_remove()
            return
        parts = []
        for dependency in version.dependencies[:8]:
            title = self._dep_titles.get(dependency.project_id, dependency.project_id)
            parts.append(f"{dependency.type_label} {title}")
        suffix = " …" if len(version.dependencies) > 8 else ""
        self.deps_var.set(
            "依赖：" + "，".join(parts) + suffix
            + "（只展示依赖，不自动递归下载）"
        )
        self.deps_label.grid()

    def _load_dependency_titles(self, generation: int, version: ContentVersion | None) -> None:
        if version is None or not version.dependencies:
            return
        if self._source_id() != SOURCE_MODRINTH:
            return
        ids = [
            dependency.project_id
            for dependency in version.dependencies[:12]
            if dependency.project_id not in self._dep_titles
        ]
        if not ids:
            return
        try:
            source = self._source()
        except LauncherError:
            return
        if not isinstance(source, ModrinthSource):
            return
        target_version = version

        def worker() -> None:
            try:
                projects = source.projects(ids)
            except Exception:
                return
            mapping = {project.id: project.title for project in projects}
            self._post("dep_titles_done", generation, mapping, target_version.id)

        threading.Thread(target=worker, daemon=True, name="content-deps").start()

    def _on_dep_titles_done(self, generation: int, mapping: dict, version_id: str) -> None:
        self._dep_titles.update(mapping)
        if (
            generation == self._version_gen
            and self._selected_version is not None
            and self._selected_version.id == version_id
        ):
            self._update_deps_label(self._selected_version)

    # ------------------------------------------------------------------
    # Target directory
    # ------------------------------------------------------------------

    def _browse_target(self) -> None:
        content_type = self._type_id()
        if content_type == "modpack":
            return
        initial = self._target_text()
        path = filedialog.askdirectory(
            parent=self,
            title="选择安装目录",
            initialdir=initial if Path(initial).is_dir() else str(Path.home()),
        )
        if not path:
            return
        self._target_override = Path(path)
        self._update_target_text()
        self._update_install_state()

    def _browse_world(self) -> None:
        path = filedialog.askdirectory(
            parent=self, title="选择 Minecraft 世界文件夹（包含 level.dat）"
        )
        if not path:
            return
        try:
            world = validate_world_dir(Path(path))
        except LauncherError as exc:
            self._show_error("世界目录无效", str(exc))
            return
        name = world.name
        base = name
        counter = 2
        while name in self._world_map and self._world_map[name] != world:
            name = f"{base} ({counter})"
            counter += 1
        self._world_map[name] = world
        self.world_combo.configure(values=list(self._world_map))
        self.world_var.set(name)
        self._update_target_text()
        self._update_install_state()

    def _update_install_state(self) -> None:
        if not hasattr(self, "install_button"):
            return
        enabled = (
            not self._busy
            and self._selected_project is not None
            and self._selected_version is not None
            and self._selected_version.primary_file is not None
        )
        if enabled:
            file = self._selected_version.primary_file
            if file is None or not file.url or not file.sha1:
                enabled = False
        if enabled and self._type_id() == "datapack":
            try:
                self._world_path()
            except LauncherError:
                enabled = False
        self.install_button.configure(state="normal" if enabled else "disabled")
        if hasattr(self, "enqueue_button"):
            self.enqueue_button.configure(state="normal" if enabled else "disabled")
        if not enabled:
            self.cancel_button.configure(state="disabled")

