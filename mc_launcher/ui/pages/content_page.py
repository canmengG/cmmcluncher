"""Content / resources center page (Modrinth / CurseForge / local modpack archives)."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from ...core.content import (
    CONTENT_TYPES,
    ContentProject,
    ContentVersion,
    SORT_OPTIONS,
)
from ...core.net import (
    PauseToken,
    SpeedTracker,
)
from ..icon_loader import AsyncIconLoader
from ..theme import (
    ACCENT,
    ACCENT_SOFT,
    BLUE,
    BORDER,
    CARD,
    CARD_ALT,
    CARD_HOVER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    SELECT_BG,
    TEXT,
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

from .content_browser_mixin import ContentBrowserMixin
from .content_install_mixin import ContentInstallMixin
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


class ContentPage(ContentBrowserMixin, ContentInstallMixin, ctk.CTkFrame):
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
