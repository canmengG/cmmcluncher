"""Content / resources center page (Modrinth / CurseForge / local modpack archives)."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import webbrowser
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ...core.content import (
    CONTENT_TYPES,
    ContentError,
    ContentProject,
    ContentSearchResult,
    ContentVersion,
    ModrinthSource,
    SOURCE_CURSEFORGE,
    SOURCE_MODRINTH,
    SORT_OPTIONS,
    build_content_plan,
    content_instance_name,
    content_type_label,
    default_target_dir,
    get_content_source,
    install_content,
    list_worlds,
    read_content_sidecar,
    read_mrpack,
    select_best_version,
    validate_world_dir,
)
from ...core.errors import LauncherError
from ...core.mirrors import source_by_label
from ...core.modpack import (
    build_instance_plan,
    download_and_install_launchable_modpack,
    format_instance_plan,
    install_instance,
    resolve_modpack_dependencies,
)
from ...core.net import (
    CancelledError,
    PauseToken,
    SpeedTracker,
    format_eta,
    format_speed,
    human_size,
)
from ...core.paths import normalize_game_root, version_game_dir
from ...core.version import base_game_version
from ..dialogs.cf_key import CurseForgeKeyDialog
from ..icon_loader import AsyncIconLoader, _TYPE_LETTERS
from ..theme import (
    ACCENT,
    ACCENT_HOVER,
    ACCENT_SOFT,
    BLUE,
    BORDER,
    CARD,
    CARD_ALT,
    CARD_HOVER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    RED,
    SELECT_BG,
    TEXT,
    YELLOW,
    make_button,
    make_card,
    make_combo,
    make_entry,
    make_label,
    make_progressbar,
    make_treeview,
    resolve_color,
)
from .installed_panel import InstalledContentPanel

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


class ContentPage(ctk.CTkFrame):
    """Modernized content center page routing logs to the app's unified log drawer."""

    def __init__(self, master: tk.Misc, app) -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.font = app._font_family
        self._closed = False
        self._queue: queue.Queue[tuple[str, tuple]] = queue.Queue()
        self._busy = False
        self._installing = False
        self._search_gen = 0
        self._version_gen = 0
        self._install_gen = 0
        self._inspect_gen = 0
        self._search_after: str | None = None
        self._install_cancel: threading.Event | None = None
        self._install_pause: PauseToken | None = None
        self._install_speed: SpeedTracker | None = None
        self._projects: list[ContentProject] = []
        self._project_map: dict[str, ContentProject] = {}
        self._versions: list[ContentVersion] = []
        self._shown_versions: list[ContentVersion] = []
        self._version_labels: list[str] = []
        self._selected_project: ContentProject | None = None
        self._selected_version: ContentVersion | None = None
        self._sources: dict[tuple[str, str], object] = {}
        self._tags_loaded: set[str] = set()
        self._tags_loading: set[str] = set()
        self._game_versions: dict[str, list] = {}
        self._category_cache: dict[tuple[str, str], list] = {}
        self._category_loading: set[tuple[str, str]] = set()
        self._category_loaded: set[tuple[str, str]] = set()
        self._dep_titles: dict[str, str] = {}
        self._target_override: Path | None = None
        self._world_map: dict[str, Path] = {}
        self._installed_ids: set[str] = set()
        self._version_autoset = False
        self._icon_loader = AsyncIconLoader(self)
        self._tree_images: dict[str, object] = {}
        self._tree_placeholder_iids: set[str] = set()
        self._detail_icon_image: object | None = None
        self._build_variables()
        self._build_ui()
        self.after(80, self._poll)
        self.after(220, self._initial_refresh)

    def _build_variables(self) -> None:
        configured_type = str(self.app._config.get("content_type", "Mod"))
        if configured_type not in TYPE_BY_LABEL:
            configured_type = "Mod"
        configured_source = str(self.app._config.get("content_source", "Modrinth"))
        if configured_source not in SOURCE_BY_LABEL:
            configured_source = "Modrinth"
        self.type_var = tk.StringVar(value=configured_type)
        self.source_var = tk.StringVar(value=configured_source)
        self.query_var = tk.StringVar()
        self.category_var = tk.StringVar(value=ALL)
        self.game_version_var = tk.StringVar(value=ALL)
        self.loader_var = tk.StringVar(value=ALL)
        self.sort_var = tk.StringVar(value="相关度")
        self.status_var = tk.StringVar(value="输入关键词，或留空后搜索全部内容")
        self.hint_var = tk.StringVar(
            value="Modrinth 公共 API，无需 Key；搜索在服务端按类型/版本/加载器筛选。"
        )
        self.target_var = tk.StringVar(value="—")
        self.world_var = tk.StringVar(value="（没有找到世界）")
        self.title_var = tk.StringVar(value="尚未选择项目")
        self.desc_var = tk.StringVar(
            value="在结果表中选择一个项目，即可查看版本、依赖和安装位置。"
        )
        self.meta_var = tk.StringVar(value="")
        self.deps_var = tk.StringVar(value="")
        self.progress_var = tk.StringVar(value="")
        self.version_var = tk.StringVar()
        preferred = ""
        if self.app.selected_version is not None:
            preferred = self.app.selected_version.version_id
        if preferred:
            self.game_version_var.set(preferred)
            self._version_autoset = True

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        mode_card = make_card(self)
        mode_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        mode_bar = ctk.CTkFrame(mode_card, fg_color="transparent")
        mode_bar.pack(fill="x", padx=16, pady=8)
        mode_bar.grid_columnconfigure(1, weight=1)

        self.mode_var = tk.StringVar(value="在线浏览")
        self.mode_switch = ctk.CTkSegmentedButton(
            mode_bar,
            values=["在线浏览", "已安装管理"],
            variable=self.mode_var,
            command=self.show_mode,
            height=30,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            selected_color=ACCENT_SOFT,
            selected_hover_color=SELECT_BG,
            unselected_color=CARD,
            unselected_hover_color=CARD_HOVER,
            text_color=TEXT,
            font=ctk.CTkFont(family=self.font, size=12, weight="bold"),
        )
        self.mode_switch.grid(row=0, column=0, sticky="w")
        make_label(
            mode_bar,
            "在线搜索 Modrinth / CurseForge，或切换「已安装管理」启用、禁用、删除与更新本地文件",
            font_family=self.font,
            size=11,
            text_color=MUTED,
        ).grid(row=0, column=1, sticky="e")

        self.content_stack = ctk.CTkFrame(self, fg_color="transparent")
        self.content_stack.grid(row=1, column=0, sticky="nsew")
        self.content_stack.grid_columnconfigure(0, weight=1)
        self.content_stack.grid_rowconfigure(0, weight=1)

        self.browse_frame = ctk.CTkFrame(self.content_stack, fg_color="transparent")
        self.browse_frame.grid(row=0, column=0, sticky="nsew")
        self.browse_frame.grid_columnconfigure(0, weight=1)
        self.browse_frame.grid_rowconfigure(1, weight=1)

        self.installed_panel = InstalledContentPanel(self.content_stack, self.app)
        self.installed_panel.grid(row=0, column=0, sticky="nsew")

        self._build_filters(self.browse_frame)
        self._build_results(self.browse_frame)
        self._build_detail(self.browse_frame)
        self.browse_frame.tkraise()

    def show_mode(self, mode: str) -> None:
        target = "已安装管理" if mode == "已安装管理" else "在线浏览"
        self.mode_var.set(target)
        if target == "已安装管理":
            self.installed_panel.refresh_context()
            self.installed_panel.tkraise()
        else:
            self.refresh_context()
            self.browse_frame.tkraise()

    def _build_filters(self, parent=None) -> None:
        card = make_card(parent or self.browse_frame)
        card.grid(row=0, column=0, sticky="ew")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=10)
        for column, weight in ((1, 2), (3, 1), (5, 1), (7, 1)):
            body.grid_columnconfigure(column, weight=weight)
        body.grid_columnconfigure(8, weight=0)

        make_label(body, "内容类型", font_family=self.font, size=12).grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=3
        )
        self.type_combo = make_combo(
            body,
            self.type_var,
            [TYPE_LABELS[key] for key in CONTENT_TYPES],
            command=lambda _v: self._on_type_change(),
            width=120,
            font_family=self.font,
        )
        self.type_combo.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=3)

        make_label(body, "来源", font_family=self.font, size=12).grid(
            row=0, column=2, sticky="w", padx=(0, 8), pady=3
        )
        self.source_combo = make_combo(
            body,
            self.source_var,
            list(SOURCE_BY_LABEL),
            command=lambda _v: self._on_source_change(),
            width=120,
            font_family=self.font,
        )
        self.source_combo.grid(row=0, column=3, sticky="ew", padx=(0, 12), pady=3)

        make_label(body, "搜索", font_family=self.font, size=12).grid(
            row=0, column=4, sticky="w", padx=(0, 8), pady=3
        )
        self.search_entry = make_entry(
            body,
            self.query_var,
            placeholder_text="输入 Mod / 整合包关键词…",
            font_family=self.font,
        )
        self.search_entry.grid(row=0, column=5, columnspan=3, sticky="ew", pady=3)
        self.search_entry.bind("<Return>", self._on_search_enter)
        self.search_entry.bind("<KeyRelease>", self._on_query_key)
        self.search_button = make_button(
            body, "搜索", self._search, primary=True, font_family=self.font, width=96
        )
        self.search_button.grid(row=0, column=8, sticky="e", padx=(10, 0), pady=3)

        make_label(body, "分类", font_family=self.font, size=12).grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=3
        )
        self.category_combo = make_combo(
            body,
            self.category_var,
            [ALL],
            command=lambda _v: self._schedule_search(50),
            width=140,
            font_family=self.font,
        )
        self.category_combo.grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=3)

        make_label(body, "游戏版本", font_family=self.font, size=12).grid(
            row=1, column=2, sticky="w", padx=(0, 8), pady=3
        )
        self.game_version_combo = make_combo(
            body,
            self.game_version_var,
            [ALL],
            command=lambda _v: self._schedule_search(50),
            state="normal",
            width=120,
            font_family=self.font,
        )
        self.game_version_combo.grid(row=1, column=3, sticky="ew", padx=(0, 12), pady=3)

        make_label(body, "加载器", font_family=self.font, size=12).grid(
            row=1, column=4, sticky="w", padx=(0, 8), pady=3
        )
        self.loader_combo = make_combo(
            body,
            self.loader_var,
            ["全部", "Fabric", "Forge", "NeoForge", "Quilt"],
            command=lambda _v: self._schedule_search(50),
            width=110,
            font_family=self.font,
        )
        self.loader_combo.grid(row=1, column=5, sticky="ew", padx=(0, 12), pady=3)

        make_label(body, "排序", font_family=self.font, size=12).grid(
            row=1, column=6, sticky="w", padx=(0, 8), pady=3
        )
        self.sort_combo = make_combo(
            body,
            self.sort_var,
            [label for _key, label in SORT_OPTIONS],
            command=lambda _v: self._schedule_search(50),
            width=105,
            font_family=self.font,
        )
        self.sort_combo.grid(row=1, column=7, sticky="ew", padx=(0, 12), pady=3)

        self.refresh_button = make_button(
            body, "刷新筛选", self._search, font_family=self.font, width=96
        )
        self.refresh_button.grid(row=1, column=8, sticky="e", padx=(10, 0), pady=3)

        make_label(
            body,
            textvariable=self.hint_var,
            font_family=self.font,
            size=11,
            text_color=MUTED,
            anchor="w",
            justify="left",
        ).grid(row=2, column=0, columnspan=8, sticky="w", pady=(6, 0))
        self.key_button = make_button(
            body, "CurseForge Key…", self._configure_key, font_family=self.font, width=130
        )
        self.key_button.grid(row=2, column=8, sticky="e", padx=(10, 0), pady=(6, 0))

    def _build_results(self, parent=None) -> None:
        card = make_card(parent or self.browse_frame)
        card.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        card.grid_rowconfigure(1, weight=1)
        card.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))
        header.grid_columnconfigure(0, weight=1)
        self.result_count_var = tk.StringVar(value="搜索结果")
        make_label(
            header,
            textvariable=self.result_count_var,
            font_family=self.font,
            size=13,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        make_label(
            header,
            "选中项目后在下方查看版本；双击可直接打开项目页面",
            font_family=self.font,
            size=11,
            text_color=MUTED,
        ).grid(row=0, column=1, sticky="e")
        self.archive_button = make_button(
            header, "从压缩包安装…", self._install_from_archive, font_family=self.font, width=132
        )
        self.archive_button.grid(row=0, column=2, sticky="e", padx=(10, 0))

        headings = {
            "author": ("作者", 100, "w"),
            "type": ("类型", 70, "center"),
            "categories": ("分类", 160, "w"),
            "downloads": ("下载量", 90, "e"),
            "updated": ("最近更新", 95, "center"),
            "installed": ("已安装", 70, "center"),
        }
        table_box, self.tree, _scroll = make_treeview(
            card,
            ("author", "type", "categories", "downloads", "updated", "installed"),
            headings,
            height=7,
            stretch_columns=("categories",),
            show_tree_column=True,
            tree_heading=("名称", 250, "w"),
            style_name="ContentIcon.Treeview",
        )
        table_box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 12))
        self.tree.bind("<<TreeviewSelect>>", self._on_project_select)
        self.tree.bind("<Double-1>", self._on_project_open)
        self.refresh_theme()

    def _build_detail(self, parent=None) -> None:
        card = make_card(parent or self.browse_frame)
        card.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=10)
        body.grid_columnconfigure(1, weight=1)

        header_block = ctk.CTkFrame(body, fg_color="transparent")
        header_block.grid(row=0, column=0, columnspan=4, rowspan=3, sticky="ew")
        header_block.grid_columnconfigure(1, weight=1)

        self.detail_icon_frame = ctk.CTkFrame(
            header_block,
            width=60,
            height=60,
            fg_color=CARD_ALT,
            border_color=BORDER,
            border_width=1,
            corner_radius=12,
        )
        self.detail_icon_frame.grid(row=0, column=0, rowspan=3, sticky="nw", padx=(0, 14))
        self.detail_icon_frame.grid_propagate(False)
        self.detail_icon_frame.grid_rowconfigure(0, weight=1)
        self.detail_icon_frame.grid_columnconfigure(0, weight=1)
        self.detail_icon_label = ctk.CTkLabel(
            self.detail_icon_frame,
            text="",
            width=56,
            height=56,
            font=ctk.CTkFont(family=self.font, size=18, weight="bold"),
            text_color=MUTED,
        )
        self.detail_icon_label.grid(row=0, column=0, padx=3, pady=3)
        self._set_detail_icon(None)

        info_block = ctk.CTkFrame(header_block, fg_color="transparent")
        info_block.grid(row=0, column=1, rowspan=3, sticky="nsew")
        info_block.grid_columnconfigure(0, weight=1)

        make_label(
            info_block,
            textvariable=self.title_var,
            font_family=self.font,
            size=15,
            weight="bold",
            text_color=TEXT,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.link_button = make_button(
            info_block, "项目页面", self._open_project_page, font_family=self.font, width=88
        )
        self.link_button.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.copy_link_button = make_button(
            info_block, "复制链接", self._copy_project_link, font_family=self.font, width=88
        )
        self.copy_link_button.grid(row=0, column=2, sticky="e", padx=(8, 0))
        self.link_button.configure(state="disabled")
        self.copy_link_button.configure(state="disabled")

        make_label(
            info_block,
            textvariable=self.desc_var,
            font_family=self.font,
            size=12,
            text_color=MUTED,
            justify="left",
            anchor="w",
            wraplength=760,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 2))
        make_label(
            info_block,
            textvariable=self.meta_var,
            font_family=self.font,
            size=11,
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=760,
        ).grid(row=2, column=0, columnspan=3, sticky="w")

        make_label(body, "版本", font_family=self.font, size=12).grid(
            row=3, column=0, sticky="w", padx=(0, 8), pady=(8, 0)
        )
        self.version_combo = make_combo(
            body,
            self.version_var,
            [""],
            command=self._on_version_change,
            state="disabled",
            font_family=self.font,
        )
        self.version_combo.grid(row=3, column=1, columnspan=3, sticky="ew", pady=(8, 0))

        self.deps_label = make_label(
            body,
            textvariable=self.deps_var,
            font_family=self.font,
            size=11,
            text_color=BLUE,
            anchor="w",
            justify="left",
            wraplength=820,
        )
        self.deps_label.grid(row=4, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.deps_label.grid_remove()

        make_label(body, "安装到", font_family=self.font, size=12).grid(
            row=5, column=0, sticky="w", padx=(0, 8), pady=(8, 0)
        )
        self.target_entry = make_entry(
            body, self.target_var, state="readonly", font_family=self.font
        )
        self.target_entry.grid(row=5, column=1, columnspan=2, sticky="ew", pady=(8, 0))
        self.browse_target_button = make_button(
            body, "浏览…", self._browse_target, font_family=self.font, width=88
        )
        self.browse_target_button.grid(row=5, column=3, sticky="e", padx=(8, 0), pady=(8, 0))

        self.world_label = make_label(body, "世界", font_family=self.font, size=12)
        self.world_label.grid(row=6, column=0, sticky="w", padx=(0, 8), pady=(6, 0))
        self.world_combo = make_combo(
            body,
            self.world_var,
            ["（没有找到世界）"],
            command=lambda _v: self._on_world_change(),
            font_family=self.font,
        )
        self.world_combo.grid(row=6, column=1, columnspan=2, sticky="ew", pady=(6, 0))
        self.world_browse_button = make_button(
            body, "浏览世界…", self._browse_world, font_family=self.font, width=96
        )
        self.world_browse_button.grid(row=6, column=3, sticky="e", padx=(8, 0), pady=(6, 0))

        actions = ctk.CTkFrame(body, fg_color="transparent")
        actions.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(10, 0))
        actions.grid_columnconfigure(0, weight=1)
        self.status_label = make_label(
            actions,
            textvariable=self.status_var,
            font_family=self.font,
            size=12,
            text_color=MUTED,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="ew")
        self.pause_button = make_button(
            actions, "暂停", self._toggle_pause, font_family=self.font, width=74
        )
        self.pause_button.grid(row=0, column=1, padx=(8, 0))
        self.pause_button.configure(state="disabled")
        self.cancel_button = make_button(
            actions, "取消", self._cancel_install, font_family=self.font, width=74
        )
        self.cancel_button.grid(row=0, column=2, padx=(8, 0))
        self.cancel_button.configure(state="disabled")
        self.enqueue_button = make_button(
            actions, "加入队列", self._enqueue_selected, font_family=self.font, width=92
        )
        self.enqueue_button.grid(row=0, column=3, padx=(8, 0))
        self.enqueue_button.configure(state="disabled")
        self.install_button = make_button(
            actions,
            "下载并安装",
            self._install,
            primary=True,
            font_family=self.font,
            width=116,
        )
        self.install_button.grid(row=0, column=4, padx=(8, 0))
        self.install_button.configure(state="disabled")

        self.progress_bar = make_progressbar(actions, height=8)
        self.progress_bar.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        self.progress_label = make_label(
            actions,
            textvariable=self.progress_var,
            font_family=self.font,
            size=11,
            text_color=MUTED,
            anchor="e",
        )
        self.progress_label.grid(row=1, column=4, sticky="e", padx=(8, 0), pady=(8, 0))
        self.progress_bar.grid_remove()
        self.progress_label.grid_remove()

    def refresh_theme(self) -> None:
        self.tree.tag_configure("installed", foreground=resolve_color(ACCENT))
        if hasattr(self, "_icon_loader"):
            self._icon_loader.clear_theme_placeholders()
            placeholder = self._icon_loader.placeholder_tree_image(self._type_id())
            for iid in list(self._tree_placeholder_iids):
                if self.tree.exists(iid):
                    self._tree_images[iid] = placeholder
                    self.tree.item(iid, image=placeholder)
            if hasattr(self, "detail_icon_label"):
                self._set_detail_icon(self._selected_project)
        if hasattr(self, "installed_panel"):
            self.installed_panel.refresh_theme()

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
    # Queue and small UI helpers
    # ------------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._busy or (
            hasattr(self, "installed_panel") and self.installed_panel.busy
        )

    def _post(self, event: str, *payload) -> None:
        self._queue.put((event, payload))

    def _poll(self) -> None:
        if self._closed:
            return
        try:
            while True:
                event, payload = self._queue.get_nowait()
                handler = getattr(self, f"_on_{event}", None)
                if handler is not None:
                    try:
                        handler(*payload)
                    except Exception as exc:  # noqa: BLE001
                        self._log(f"界面事件处理失败：{exc}", "error")
        except queue.Empty:
            pass
        if not self._closed:
            try:
                self.after(80, self._poll)
            except tk.TclError:
                pass

    def _thread_log(self, message: str) -> None:
        self._post("log", str(message), "muted")

    def _on_log(self, message: str, tag: str = "muted") -> None:
        self._log(message, tag)

    def _log(self, message: str, tag: str = "info") -> None:
        if self._closed:
            return
        self.app._append_log(str(message).rstrip(), tag)

    def _clear_log(self) -> None:
        self.app._clear_log()

    def _status_label_update(self, text: str, color: str | tuple[str, str] = MUTED) -> None:
        self.status_var.set(text)
        if hasattr(self, "status_label"):
            self.status_label.configure(text_color=color)

    def _show_error(self, title: str, message: str) -> None:
        messagebox.showerror(title, message, parent=self)

    def _set_busy(self, busy: bool, status: str | None = None) -> None:
        self._busy = busy
        self.search_button.configure(state="disabled" if busy else "normal")
        self.refresh_button.configure(state="disabled" if busy else "normal")
        self.type_combo.configure(state="disabled" if busy else "readonly")
        self.source_combo.configure(state="disabled" if busy else "readonly")
        if hasattr(self, "archive_button"):
            self.archive_button.configure(state="disabled" if busy else "normal")
        self.cancel_button.configure(
            state="normal" if busy and self._installing else "disabled"
        )
        if status:
            self._status_label_update(status, BLUE if busy else MUTED)
        self._update_install_state()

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

    # ------------------------------------------------------------------
    # Install
    # ------------------------------------------------------------------

    def _confirm(self, title: str, message: str) -> bool:
        return messagebox.askyesno(title, message, parent=self)

    def _install(self) -> None:
        if self._closed or self._busy:
            return
        project = self._selected_project
        version = self._selected_version
        if project is None or version is None:
            return
        file = version.primary_file
        if file is None:
            self._show_error("无法安装", "该版本没有可下载文件。")
            return
        try:
            game_root = self._game_root_dir()
        except LauncherError as exc:
            self._show_error("游戏目录不可用", str(exc))
            return
        content_type = self._type_id()
        label = content_type_label(content_type)
        if content_type == "modpack":
            instance = content_instance_name(project.slug, version.version_number)
            message = (
                f"项目：{project.title}\n"
                f"版本：{version.version_number}\n"
                f"文件：{file.filename}（{human_size(file.size)}）\n"
                f"游戏版本：{version.game_version_text or '以压缩包声明为准'}\n"
                f"加载器：{version.loader_text or '以压缩包声明为准'}\n"
                f"实例目录：{game_root / 'versions' / instance}\n\n"
                "将下载 .mrpack、校验 SHA-1，并自动安装对应的 Minecraft + "
                "Fabric/Forge/NeoForge/Quilt，创建独立版本；"
                "版本目录本身就是隔离游戏目录。\n\n"
                "是否继续？"
            )
            if not self._confirm("确认下载并安装整合包", message):
                return
            self._start_modpack_install(project, version, file, game_root)
            return

        world_dir: Path | None = None
        try:
            game_dir = self._game_dir()
            if content_type == "datapack":
                world_dir = self._world_path()
            target = self._target_dir()
            plan = build_content_plan(
                project,
                version,
                file,
                game_dir,
                content_type,
                target_dir=target,
                world_dir=world_dir,
            )
            if plan.dest.exists():
                if not self._confirm(
                    "文件已存在",
                    f"目标文件已存在：\n{plan.dest}\n\n确定覆盖吗？",
                ):
                    return
                plan = build_content_plan(
                    project,
                    version,
                    file,
                    game_dir,
                    content_type,
                    target_dir=target,
                    world_dir=world_dir,
                    overwrite=True,
                )
        except LauncherError as exc:
            self._show_error("无法安装", str(exc))
            return
        message = (
            f"项目：{project.title}\n"
            f"版本：{version.version_number}\n"
            f"类型：{label}\n"
            f"文件：{plan.filename}（{human_size(plan.size)}）\n"
            f"目标：{plan.dest}\n"
            f"来源：{project.source}\n\n"
            "下载后会校验 SHA-1，并记录到 .mc-launcher-content.json。\n"
            "是否继续？"
        )
        if not self._confirm("确认下载并安装", message):
            return
        self._start_content_install(plan)

    def _enqueue_selected(self) -> None:
        if self._closed or self._busy:
            return
        project = self._selected_project
        version = self._selected_version
        if project is None or version is None:
            return
        file = version.primary_file
        if file is None:
            self._show_error("无法加入队列", "该版本没有可下载文件。")
            return
        try:
            game_root = self._game_root_dir()
        except LauncherError as exc:
            self._show_error("游戏目录不可用", str(exc))
            return
        content_type = self._type_id()
        label = content_type_label(content_type)
        workers = self.app._threads_value()
        deep = bool(self.app.deep_verify_var.get())
        if content_type == "modpack":
            instance = content_instance_name(project.slug, version.version_number)
            message = (
                f"项目：{project.title}\n"
                f"版本：{version.version_number}\n"
                f"文件：{file.filename}（{human_size(file.size)}）\n"
                f"实例目录：{game_root / 'versions' / instance}\n\n"
                "将加入下载队列，在后台依次下载 .mrpack 并安装对应的 "
                "Minecraft + 加载器。队列可在左侧“下载队列”页面查看、暂停或取消。\n\n"
                "是否加入队列？"
            )
            if not self._confirm("加入下载队列", message):
                return
            self.app.enqueue_modpack_install(
                project,
                version,
                file,
                game_root,
                source=self._modpack_source(),
                client=self._modpack_client(),
                java_path=self._selected_java_path(),
                deep=deep,
                workers=workers,
            )
            self._status_label_update("已加入下载队列", ACCENT)
            self._log(f"已加入下载队列：{project.title} / {version.version_number}", "success")
            return

        world_dir: Path | None = None
        try:
            game_dir = self._game_dir()
            if content_type == "datapack":
                world_dir = self._world_path()
            target = self._target_dir()
            plan = build_content_plan(
                project,
                version,
                file,
                game_dir,
                content_type,
                target_dir=target,
                world_dir=world_dir,
            )
            if plan.dest.exists():
                if not self._confirm(
                    "文件已存在",
                    f"目标文件已存在：\n{plan.dest}\n\n确定覆盖吗？",
                ):
                    return
                plan = build_content_plan(
                    project,
                    version,
                    file,
                    game_dir,
                    content_type,
                    target_dir=target,
                    world_dir=world_dir,
                    overwrite=True,
                )
        except LauncherError as exc:
            self._show_error("无法加入队列", str(exc))
            return
        message = (
            f"项目：{project.title}\n"
            f"版本：{version.version_number}\n"
            f"类型：{label}\n"
            f"文件：{plan.filename}（{human_size(plan.size)}）\n"
            f"目标：{plan.dest}\n\n"
            "将加入下载队列，在后台依次下载并校验 SHA-1。\n"
            "队列可在左侧“下载队列”页面查看、暂停或取消。\n\n是否加入队列？"
        )
        if not self._confirm("加入下载队列", message):
            return
        try:
            client = self._source().client
        except LauncherError:
            client = None
        self.app.enqueue_content_install(
            plan,
            client=client,
            title=f"下载 {label} {project.title} / {version.version_number}",
            detail=str(plan.dest),
        )
        self._status_label_update("已加入下载队列", ACCENT)
        self._log(f"已加入下载队列：{plan.filename}", "success")

    def _start_content_install(self, plan) -> None:
        self._install_gen += 1
        generation = self._install_gen
        self._installing = True
        self._install_cancel = threading.Event()
        self._install_pause = PauseToken()
        self._install_speed = SpeedTracker()
        self._set_busy(True, "正在下载…")
        self.cancel_button.configure(state="normal")
        self.pause_button.configure(state="normal", text="暂停")
        self.progress_bar.grid()
        self.progress_label.grid()
        self.progress_bar.set(0)
        self.progress_var.set("0 B")
        try:
            client = self._source().client  # type: ignore[attr-defined]
        except LauncherError:
            client = None
        pause = self._install_pause
        self._log(f"开始下载：{plan.project.title} / {plan.filename}", "info")

        def on_progress(value: int) -> None:
            self._post(
                "install_progress", generation, int(value), int(plan.size), plan.filename
            )

        def worker() -> None:
            try:
                outcome = install_content(
                    plan,
                    client=client,
                    progress=on_progress,
                    cancel=self._install_cancel,
                    pause=pause,
                    confirmed=True,
                    logger=self._thread_log,
                )
            except CancelledError:
                self._post("install_cancelled", generation)
            except Exception as exc:  # noqa: BLE001
                self._post("install_failed", generation, str(exc))
            else:
                self._post(
                    "install_done",
                    generation,
                    outcome.message,
                    str(plan.dest),
                    plan.project.id,
                )

        threading.Thread(target=worker, daemon=True, name="content-install").start()

    def _modpack_client(self):
        try:
            return self._source().client  # type: ignore[attr-defined]
        except LauncherError:
            return None

    def _modpack_source(self):
        return source_by_label(self.app.dl_source_var.get())

    def _selected_java_path(self) -> Path | None:
        text = self.app.java_var.get().strip()
        path = Path(text) if text else None
        return path if path is not None and path.is_file() else None

    def _open_modpack_progress(self, status: str) -> None:
        self._installing = True
        self._install_cancel = threading.Event()
        self._install_pause = PauseToken()
        self._install_speed = SpeedTracker()
        self._set_busy(True, status)
        self.cancel_button.configure(state="normal")
        self.pause_button.configure(state="normal", text="暂停")
        self.progress_bar.grid()
        self.progress_label.grid()
        self.progress_bar.set(0)
        self.progress_var.set("0 B")

    def _start_modpack_install(self, project, version, file, game_root: Path) -> None:
        self._install_gen += 1
        generation = self._install_gen
        self._open_modpack_progress("正在安装整合包…")
        client = self._modpack_client()
        source = self._modpack_source()
        java_path = self._selected_java_path()
        pause = self._install_pause
        self._log(f"开始下载整合包：{project.title} / {file.filename}", "info")

        def on_progress(progress) -> None:
            self._post(
                "install_progress",
                generation,
                int(progress.downloaded),
                int(progress.total),
                str(progress.current or progress.phase),
            )

        def worker() -> None:
            try:
                outcome = download_and_install_launchable_modpack(
                    project,
                    version,
                    file,
                    game_root,
                    slug=project.slug,
                    client=client,
                    source=source,
                    java_path=java_path,
                    progress=on_progress,
                    cancel=self._install_cancel,
                    pause=pause,
                    confirmed=True,
                    logger=self._thread_log,
                )
            except CancelledError:
                self._post("install_cancelled", generation)
            except Exception as exc:  # noqa: BLE001
                self._post("install_failed", generation, str(exc))
            else:
                self._post(
                    "modpack_done",
                    generation,
                    outcome.message,
                    str(outcome.instance_dir),
                    project.id,
                    str(outcome.version_id or ""),
                    bool(outcome.launchable),
                )

        threading.Thread(target=worker, daemon=True, name="content-modpack").start()

    def _install_from_archive(self) -> None:
        if self._closed or self._busy:
            return
        path = filedialog.askopenfilename(
            parent=self,
            title="选择整合包压缩包（.mrpack / .zip）",
            filetypes=(
                ("Modrinth 整合包", "*.mrpack"),
                ("ZIP 压缩包", "*.zip"),
                ("所有文件", "*.*"),
            ),
        )
        if not path:
            return
        try:
            game_root = self._game_root_dir()
        except LauncherError as exc:
            self._show_error("游戏目录不可用", str(exc))
            return
        self._inspect_gen += 1
        generation = self._inspect_gen
        self._set_busy(True, "正在检查压缩包…")
        self._log(f"正在检查整合包压缩包：{path}", "info")

        def worker() -> None:
            try:
                index = read_mrpack(Path(path))
                dependencies = resolve_modpack_dependencies(index)
                plan = build_instance_plan(index, game_root, launch=True)
            except Exception as exc:  # noqa: BLE001
                self._post("archive_failed", generation, str(exc))
            else:
                self._post(
                    "archive_ready", generation, str(path), plan, dependencies
                )

        threading.Thread(target=worker, daemon=True, name="modpack-inspect").start()

    def _on_archive_failed(self, generation: int, message: str) -> None:
        if generation != self._inspect_gen:
            return
        self._set_busy(False)
        self._status_label_update("压缩包无效", RED)
        self._log(f"整合包压缩包检查失败：{message}", "error")
        self._show_error("无法安装该压缩包", message)

    def _on_archive_ready(self, generation: int, path: str, plan, dependencies) -> None:
        if generation != self._inspect_gen:
            return
        self._set_busy(False)
        detail = format_instance_plan(plan)
        if plan.index.format == "curseforge" and plan.index.curseforge_files:
            cf_key = str(self.app._config.get("curseforge_api_key", "")).strip()
            if not cf_key:
                detail += (
                    "\n\n提示：当前未配置 CurseForge API Key，将先安装游戏/加载器并解压 overrides，"
                    "同时在实例目录生成 curseforge-manual-downloads.txt 手动下载清单。"
                )
        if not dependencies.launchable and dependencies.reason:
            detail += f"\n\n注意：{dependencies.reason}"
        if not self._confirm(
            "确认安装本地整合包",
            f"{detail}\n\n压缩包：{path}\n\n"
            "将校验 ZIP、下载缺失内容并创建隔离实例。是否继续？",
        ):
            self._status_label_update("已取消", MUTED)
            return

        overwrite = False
        if plan.version_dir.exists() and any(plan.version_dir.iterdir()):
            if messagebox.askyesno(
                "实例已存在",
                f"实例版本目录已存在：\n{plan.version_dir}\n\n"
                "是否覆盖同名文件并更新这个实例？\n"
                "选择“否”将只补齐缺失文件，遇到不同内容的同名文件会报错。",
                parent=self,
            ):
                overwrite = True
        if overwrite:
            plan = replace(plan, overwrite=True)
        if messagebox.askyesno(
            "加入下载队列",
            "是否把本地整合包加入下载队列？\n\n"
            "选择“是”会在后台依次安装，可在左侧“下载队列”页面中查看进度。\n"
            "选择“否”将立即开始安装。",
            parent=self,
        ):
            self.app.enqueue_archive_install(
                plan,
                source=self._modpack_source(),
                client=self._modpack_client(),
                java_path=self._selected_java_path(),
                deep=bool(self.app.deep_verify_var.get()),
                workers=self.app._threads_value(),
            )
            self._status_label_update("已加入下载队列", ACCENT)
            self._log(f"已加入下载队列：{plan.index.name}", "success")
            return
        self._start_archive_install(plan)

    def _start_archive_install(self, plan) -> None:
        self._install_gen += 1
        generation = self._install_gen
        self._open_modpack_progress("正在安装本地整合包…")
        client = self._modpack_client()
        source = self._modpack_source()
        java_path = self._selected_java_path()
        pause = self._install_pause
        self._log(f"开始安装本地整合包：{plan.index.archive}", "info")

        def on_progress(progress) -> None:
            self._post(
                "install_progress",
                generation,
                int(progress.downloaded),
                int(progress.total),
                str(progress.current or progress.phase),
            )

        def worker() -> None:
            try:
                cf_key = str(self.app._config.get("curseforge_api_key", "")).strip()
                outcome = install_instance(
                    plan,
                    confirmed=True,
                    source=source,
                    client=client,
                    java_path=java_path,
                    progress=on_progress,
                    cancel=self._install_cancel,
                    pause=pause,
                    logger=self._thread_log,
                    curseforge_api_key=cf_key,
                )
            except CancelledError:
                self._post("install_cancelled", generation)
            except Exception as exc:  # noqa: BLE001
                self._post("install_failed", generation, str(exc))
            else:
                self._post(
                    "modpack_done",
                    generation,
                    outcome.message,
                    str(outcome.instance_dir),
                    "",
                    str(outcome.version_id or ""),
                    bool(outcome.launchable),
                )

        threading.Thread(target=worker, daemon=True, name="modpack-install").start()

    def _on_install_progress(
        self, generation: int, downloaded: int, total: int, current: str
    ) -> None:
        if generation != self._install_gen:
            return
        fraction = 0.0 if total <= 0 else max(0.0, min(1.0, downloaded / total))
        self.progress_bar.set(fraction)
        parts = [
            f"{human_size(downloaded)} / {human_size(total)}"
            if total > 0
            else human_size(downloaded)
        ]
        paused = self._install_pause is not None and self._install_pause.paused
        if self._install_speed is not None and not paused:
            metrics = self._install_speed.update(downloaded, total)
            speed_txt = format_speed(metrics.bytes_per_sec)
            if speed_txt != "—":
                parts.append(speed_txt)
                eta_txt = format_eta(metrics.eta_seconds)
                if eta_txt != "—":
                    parts.append(f"剩 {eta_txt}")
        self.progress_var.set(" · ".join(parts))
        if current:
            self._status_label_update(f"正在下载：{current}", BLUE)

    def _finish_install(self) -> None:
        self._installing = False
        self._install_cancel = None
        self._install_pause = None
        self._install_speed = None
        self._set_busy(False)
        self.cancel_button.configure(state="disabled")
        self.pause_button.configure(state="disabled", text="暂停")
        self.progress_bar.grid_remove()
        self.progress_label.grid_remove()
        self._refresh_installed()

    def _on_install_done(
        self, generation: int, message: str, dest: str, project_id: str
    ) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_bar.set(1.0)
        self.progress_var.set("完成")
        self._status_label_update("安装完成", ACCENT)
        self._installed_ids.add(str(project_id))
        for iid, project in self._project_map.items():
            if project.id == str(project_id) and self.tree.exists(iid):
                values = list(self.tree.item(iid, "values"))
                if values:
                    values[-1] = "已安装"
                    self.tree.item(iid, values=values, tags=("installed",))
        self._log(f"{message}\n目标：{dest}", "success")
        messagebox.showinfo("安装完成", f"{message}\n\n{dest}", parent=self)

    def _on_modpack_done(
        self,
        generation: int,
        message: str,
        instance: str,
        project_id: str,
        version_id: str = "",
        launchable: bool = False,
    ) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_bar.set(1.0)
        self.progress_var.set("完成")
        if launchable and version_id:
            self._status_label_update("整合包已可启动", ACCENT)
        else:
            self._status_label_update("整合包内容已整理", YELLOW)
        if project_id:
            self._installed_ids.add(str(project_id))
            for iid, project in self._project_map.items():
                if project.id == str(project_id) and self.tree.exists(iid):
                    values = list(self.tree.item(iid, "values"))
                    if values:
                        values[-1] = "已安装"
                        self.tree.item(iid, values=values, tags=("installed",))
        self._log(f"{message}\n实例目录：{instance}", "success")
        if launchable and version_id:
            self.app._preferred_version = version_id
            self.app._refresh_versions()
            messagebox.showinfo(
                "整合包安装完成",
                f"{message}\n\n"
                f"已创建可启动版本：{version_id}\n"
                f"隔离游戏目录：{instance}\n\n"
                "启动器会刷新版本列表并自动选中该实例。",
                parent=self,
            )
        else:
            messagebox.showinfo(
                "整合包内容已整理",
                f"{message}\n\n实例目录：{instance}",
                parent=self,
            )

    def _on_install_failed(self, generation: int, message: str) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_var.set("失败")
        self._status_label_update("安装失败", RED)
        self._log(f"安装失败：{message}", "error")
        self._show_error("安装失败", message)

    def _on_install_cancelled(self, generation: int) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_var.set("已取消")
        self._status_label_update("已取消", YELLOW)
        self._log(
            "下载已取消；本次下载的文件和未完成分片已删除。", "warning"
        )

    def _toggle_pause(self) -> None:
        if self._install_pause is None:
            return
        paused = self._install_pause.toggle()
        if self._install_speed is not None:
            self._install_speed.reset()
        self.pause_button.configure(text="继续" if paused else "暂停")
        if paused:
            self._status_label_update("已暂停；点击“继续”恢复下载", YELLOW)
            self._log("下载已暂停，未完成分片会保留。", "warning")
        else:
            self._status_label_update("正在继续下载…", BLUE)
            self._log("继续下载。", "info")

    def _cancel_install(self) -> None:
        if self._install_cancel is not None:
            self._install_cancel.set()
            self._status_label_update("正在取消…", YELLOW)
            self.cancel_button.configure(state="disabled")
            self.pause_button.configure(state="disabled")

    def shutdown(self) -> None:
        self._closed = True
        if hasattr(self, "_icon_loader"):
            self._icon_loader.shutdown()
        if hasattr(self, "_tree_images"):
            self._tree_images.clear()
        self._detail_icon_image = None
        if hasattr(self, "installed_panel"):
            self.installed_panel.shutdown()
        if self._install_cancel is not None:
            self._install_cancel.set()
        if self._search_after is not None:
            try:
                self.after_cancel(self._search_after)
            except tk.TclError:
                pass
            self._search_after = None
