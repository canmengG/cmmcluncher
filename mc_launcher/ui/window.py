"""Modern CustomTkinter main window for the local Minecraft launcher."""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import APP_NAME, APP_VERSION
from ..core.auth import validate_username
from ..core.content import get_content_source, install_content, read_mrpack
from ..core.diagnostics import (
    CrashReport,
    diagnose_crash,
    export_diagnostic_bundle,
)
from ..core.errors import LauncherError
from ..core.install import (
    Progress,
    build_local_plan,
    build_plan_from_detail,
    format_verify_report,
    verify_plan,
)
from ..core.java import discover_java, pick_java, probe_java, required_java_major
from ..core.launch import build_launch_plan, cleanup_plan, start_game, stop_game
from ..core.loaders import (
    ForgeCatalog,
    LoaderBuild,
    build_fabric_plan,
    fetch_fabric_loaders,
    fetch_neoforge_builds,
    fetch_quilt_loaders,
    forge_builds,
    install_selected,
    load_forge_catalog,
    select_loader_builds,
    selected_game_detail,
)
from ..core.manifest import (
    KIND_LABELS,
    Manifest,
    RemoteVersion,
    filter_versions,
    load_manifest,
)
from ..core.mirrors import (
    DEFAULT_SOURCE_ID,
    get_source,
    loader_allowed_hosts,
    source_by_label,
    source_labels,
)
from ..core.models import (
    GameRoot,
    JavaRuntime,
    LaunchOptions,
    LaunchPlan,
    MicrosoftAccount,
    VersionSummary,
)
from ..core.modpack import (
    build_instance_plan,
    download_and_install_launchable_modpack,
    install_instance,
)
from ..core.msauth import (
    HttpAuthTransport,
    clear_saved_account,
    ensure_account_fresh,
    load_saved_account,
    save_account,
)
from ..core.net import (
    CONTENT_HOSTS,
    CancelledError,
    HttpClient,
    PauseToken,
    format_eta,
    format_speed,
    human_size,
)
from ..core.paths import (
    ensure_game_root,
    has_isolated_game_data,
    normalize_game_root,
    version_game_dir,
)
from ..core.profiles import (
    VersionProfile,
    load_version_profile,
    resolve_profile_launch_options,
)
from ..core.settings import resolve_client_id
from ..core.taskqueue import (
    TaskQueue,
    TaskResult,
    content_task_spec,
    install_task_spec,
    modpack_archive_task_spec,
    modpack_online_task_spec,
    parse_modpack_archive_spec,
    parse_modpack_online_spec,
    queue_state_path,
    rebuild_content_plan,
    validate_install_spec,
)
from ..core.version import list_versions, load_merged_version
from ..core.version_admin import version_details
from .dialogs import (
    CacheDialog,
    CrashDiagnosticsDialog,
    JavaRuntimeDialog,
    MicrosoftLoginDialog,
    VersionManagerDialog,
    VersionProfileDialog,
)
from .pages import ContentPage, DownloadPage, LaunchPage, QueuePage
from .theme import (
    ACCENT,
    ACCENT_HOVER,
    ACCENT_SOFT,
    ACCENT_TEXT,
    APPEARANCE_LABELS,
    APPEARANCE_MODES,
    BG,
    BLUE,
    BORDER,
    CARD,
    CARD_ALT,
    CARD_HOVER,
    INPUT,
    LABEL_TO_APPEARANCE,
    MUTED,
    RADIUS_BADGE,
    RADIUS_CONTROL,
    RED,
    SELECT_BG,
    SIDEBAR,
    SUBTLE,
    TEXT,
    YELLOW,
    apply_ttk_styles,
    apply_window_icon,
    center_toplevel,
    choose_font,
    configure_textbox_tags,
    make_button,
    make_card,
    make_label,
    normalize_appearance_mode,
    resolve_color,
)

NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("launch", "▶", "启动游戏"),
    ("download", "⬇", "下载 / 安装"),
    ("content", "◈", "内容 / 资源"),
    ("queue", "≡", "下载队列"),
)


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent.parent))
    return base / relative


class LauncherApp(ctk.CTk):
    """Main CustomTkinter window with sidebar navigation and unified log drawer."""

    def __init__(self) -> None:
        self._load_config()
        self.appearance_mode = normalize_appearance_mode(
            self._config.get("appearance_mode", "dark")
        )
        ctk.set_appearance_mode(self.appearance_mode)
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION}")
        self.configure(fg_color=BG)

        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        width = min(1160, max(1040, screen_w - 40))
        height = min(840, max(720, screen_h - 100))
        left = max(0, (screen_w - width) // 2)
        top = max(0, (screen_h - height) // 2 - 24)
        self.geometry(f"{width}x{height}+{left}+{top}")
        self.minsize(1000, 680)

        self._font_family = choose_font(self)
        apply_ttk_styles(self, self._font_family)

        self._ms_account: MicrosoftAccount | None = None
        self._account_warning = ""
        try:
            self._ms_account = load_saved_account()
        except LauncherError as exc:
            self._account_warning = str(exc)
        self._ms_dialog: MicrosoftLoginDialog | None = None

        self.root_info: GameRoot | None = None
        self.versions: list[VersionSummary] = []
        self.selected_version: VersionSummary | None = None
        self.java_runtimes: list[JavaRuntime] = []
        self.required_java_major: int | None = None
        self._java_runtime: JavaRuntime | None = None
        self._java_manual = bool(self._config.get("java_manual", False))
        self._isolation_manual = bool(self._config.get("isolated_manual", False))
        self._preferred_version = self._config.get("version")
        self._load_generation = 0
        self._java_generation = 0
        self._closing = False
        self._busy = False
        self.process: subprocess.Popen[str] | None = None
        self._active_plan: LaunchPlan | None = None
        self._queue: queue.Queue[tuple[str, tuple]] = queue.Queue()
        try:
            queue_concurrency = max(
                1, min(3, int(self._config.get("queue_concurrency", 1) or 1))
            )
        except (TypeError, ValueError):
            queue_concurrency = 1
        self.task_queue = TaskQueue(
            max_concurrent=queue_concurrency,
            on_change=self._queue_changed,
            log_callback=self._queue_log,
            state_path=queue_state_path(),
            runner_factory=self._build_queue_runner,
        )

        # Downloader state
        self._remote_manifest: Manifest | None = None
        self._remote_versions: list[RemoteVersion] = []
        self._fabric_games: dict[str, bool] = {}
        self._forge_catalog: ForgeCatalog | None = None
        self._loader_builds: list[LoaderBuild] = []
        self._dl_generation = 0
        self._dl_busy = False
        self._dl_cancel: threading.Event | None = None
        self._dl_pause: PauseToken | None = None
        self._dl_operation = ""
        self._dl_expected_version_id = ""
        self._version_dialog: VersionManagerDialog | None = None
        self._profile_dialog: VersionProfileDialog | None = None
        self._version_profile: VersionProfile = VersionProfile()
        self._user_terminated = False
        self._launch_started_at: float | None = None
        self._launch_game_lines: deque[str] = deque(maxlen=2000)
        self._launcher_log_lines: deque[str] = deque(maxlen=2000)
        self._last_crash_report: CrashReport | None = None
        self._crash_dialog: CrashDiagnosticsDialog | None = None
        self._cache_dialog: CacheDialog | None = None
        self._java_dialog: JavaRuntimeDialog | None = None
        self._java_warning_key: tuple | None = None

        # Layout & theme state
        self._current_page = "launch"
        self._log_expanded = False
        self._log_count = 0
        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._pages: dict[str, ctk.CTkFrame] = {}

        self._build_variables()
        self._build_ui()
        apply_window_icon(self, resource_path)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.report_callback_exception = self._on_tk_exception

        self._poll_after_id = self.after(80, self._poll_queue)
        self.after(160, self._initial_load)
        if self._account_warning:
            self.after(
                300,
                lambda: self._append_log(
                    f"无法读取已保存的微软登录：{self._account_warning}",
                    "warning",
                ),
            )
        if self.task_queue.restored_count or self.task_queue.load_warnings:
            self.after(320, self._announce_restored_queue)
        self.update_queue_badge(self.task_queue.snapshots())

    # ------------------------------------------------------------------
    # Config & variables
    # ------------------------------------------------------------------

    def _config_file(self) -> Path:
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / "MinecraftLauncher" / "config.json"
        return Path.home() / ".minecraft_launcher" / "config.json"

    def _load_config(self) -> None:
        self._config: dict = {}
        try:
            with self._config_file().open("r", encoding="utf-8-sig") as file:
                data = json.load(file)
            if isinstance(data, dict):
                self._config = data
        except (OSError, json.JSONDecodeError):
            pass

    def _save_config(self) -> None:
        data = {
            "game_dir": (
                str(self.root_info.root) if self.root_info else self.game_dir_var.get()
            ),
            "version": (
                self.selected_version.version_id if self.selected_version else ""
            ),
            "username": self.username_var.get().strip(),
            "java": self.java_var.get().strip(),
            "java_manual": self._java_manual,
            "java_runtime_dir": str(self._config.get("java_runtime_dir", "")),
            "java_component": str(self._config.get("java_component", "")),
            "memory_mb": self.memory_var.get().strip(),
            "isolated": bool(self.isolation_var.get()),
            "isolated_manual": self._isolation_manual,
            "download_source": self.dl_source_var.get(),
            "download_kind": self.dl_kind_var.get(),
            "download_loader": self.dl_loader_var.get(),
            "download_channel": self.dl_channel_var.get(),
            "deep_verify": bool(self.deep_verify_var.get()),
            "threads": self._threads_value(),
            "segments": self._segments_value(),
            "queue_concurrency": (
                self.task_queue.max_concurrent
                if hasattr(self, "task_queue")
                else int(self._config.get("queue_concurrency", 1) or 1)
            ),
            "ms_client_id": str(
                self._config.get("ms_client_id", "")
                or (
                    self.ms_client_id_var.get()
                    if hasattr(self, "ms_client_id_var")
                    else ""
                )
            ).strip(),
            "account_type": "microsoft" if self._ms_account is not None else "offline",
            "curseforge_api_key": str(self._config.get("curseforge_api_key", "")),
            "content_type": (
                self.content_page.type_var.get()
                if hasattr(self, "content_page")
                else "Mod"
            ),
            "content_source": (
                self.content_page.source_var.get()
                if hasattr(self, "content_page")
                else "Modrinth"
            ),
            "appearance_mode": self.appearance_mode,
        }
        try:
            path = self._config_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass

    def _build_variables(self) -> None:
        default_user = re.sub(r"[^A-Za-z0-9_]", "", os.environ.get("USERNAME", ""))[:16]
        if not default_user:
            default_user = "Steve"
        if self._ms_account is not None:
            default_user = self._ms_account.name
        self.game_dir_var = tk.StringVar(value=str(self._config.get("game_dir", "")))
        self.version_var = tk.StringVar()
        self.username_var = tk.StringVar(
            value=str(self._config.get("username", default_user))
        )
        if self._ms_account is not None:
            self.username_var.set(self._ms_account.name)
        self.account_var = tk.StringVar(value="")
        self.ms_client_id_var = tk.StringVar(
            value=str(self._config.get("ms_client_id", ""))
        )
        self.java_var = tk.StringVar(value=str(self._config.get("java", "")))
        self.memory_var = tk.StringVar(value=str(self._config.get("memory_mb", "2048")))
        self.isolation_var = tk.BooleanVar(
            value=bool(self._config.get("isolated", True))
        )
        self.status_var = tk.StringVar(value="等待选择游戏目录")
        self.version_hint_var = tk.StringVar(
            value="选择游戏目录后自动扫描 versions 文件夹"
        )
        self.profile_badge_var = tk.StringVar(value="")
        self.java_hint_var = tk.StringVar(value="尚未检测 Java")
        self.game_dir_hint_var = tk.StringVar(value="实际游戏目录：—")

        source_names = [label for _source_id, label in source_labels()]
        configured_source = str(self._config.get("download_source", ""))
        if configured_source not in source_names:
            configured_source = get_source(DEFAULT_SOURCE_ID).name
        kind_labels = list(KIND_LABELS.values())
        configured_kind = str(self._config.get("download_kind", "正式版"))
        if configured_kind not in kind_labels:
            configured_kind = "正式版"
        loader_labels = ["原版（Vanilla）", "Fabric", "Forge", "NeoForge", "Quilt"]
        configured_loader = str(
            self._config.get("download_loader", loader_labels[0])
        )
        if configured_loader not in loader_labels:
            configured_loader = loader_labels[0]
        channel_labels = ["稳定 / 推荐", "最新 / 实验", "全部"]
        configured_channel = str(
            self._config.get("download_channel", channel_labels[0])
        )
        if configured_channel not in channel_labels:
            configured_channel = channel_labels[0]

        self.dl_source_var = tk.StringVar(value=configured_source)
        self.dl_kind_var = tk.StringVar(value=configured_kind)
        self.dl_loader_var = tk.StringVar(value=configured_loader)
        self.dl_channel_var = tk.StringVar(value=configured_channel)
        self.dl_loader_version_var = tk.StringVar()
        self.dl_filter_var = tk.StringVar()
        self.dl_status_var = tk.StringVar(value="尚未获取远程版本列表")
        self.dl_detail_var = tk.StringVar(value="选择版本后显示下载源与完整性信息")
        self.deep_verify_var = tk.BooleanVar(
            value=bool(self._config.get("deep_verify", True))
        )
        self.dl_source_hint_var = tk.StringVar(value="")
        self.dl_version_hint_var = tk.StringVar(value="")
        self.dl_loader_hint_var = tk.StringVar(value="")
        self.threads_var = tk.StringVar(value=str(self._config.get("threads", 6)))
        self.segments_var = tk.StringVar(value=str(self._config.get("segments", 4)))

        self.appearance_var = tk.StringVar(
            value=APPEARANCE_LABELS[self.appearance_mode]
        )
        self.sidebar_account_var = tk.StringVar(value="离线账户")
        self.log_preview_var = tk.StringVar(value="启动器已就绪")
        self.log_count_var = tk.StringVar(value="0 条")

    # ------------------------------------------------------------------
    # Shell layout (sidebar + pages + collapsible log drawer)
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.sidebar = ctk.CTkFrame(
            self,
            width=204,
            corner_radius=0,
            fg_color=SIDEBAR,
            border_width=0,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self._build_sidebar(self.sidebar)

        self.workspace = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.workspace.grid(row=0, column=1, sticky="nsew")
        self.workspace.grid_columnconfigure(0, weight=1)
        self.workspace.grid_rowconfigure(0, weight=1)
        self.workspace.grid_rowconfigure(1, weight=0)

        self.page_container = ctk.CTkFrame(self.workspace, fg_color="transparent")
        self.page_container.grid(
            row=0, column=0, sticky="nsew", padx=18, pady=(16, 10)
        )
        self.page_container.grid_columnconfigure(0, weight=1)
        self.page_container.grid_rowconfigure(0, weight=1)

        self.launch_page = LaunchPage(self.page_container, self)
        self.download_page = DownloadPage(self.page_container, self)
        self.content_page = ContentPage(self.page_container, self)
        self.queue_page = QueuePage(self.page_container, self)
        self._pages = {
            "launch": self.launch_page,
            "download": self.download_page,
            "content": self.content_page,
            "queue": self.queue_page,
        }
        for page in self._pages.values():
            page.grid(row=0, column=0, sticky="nsew")

        self._build_log_drawer(self.workspace)
        self._apply_account_state()
        self._update_dl_source_hint()
        self.show_page("launch")

    def _build_sidebar(self, sidebar: ctk.CTkFrame) -> None:
        brand = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=16, pady=(20, 18))

        self.logo_canvas = tk.Canvas(
            brand,
            width=42,
            height=42,
            bg=resolve_color(SIDEBAR),
            highlightthickness=0,
        )
        self.logo_canvas.pack(side="left", padx=(0, 10))
        self.logo_canvas.create_polygon(
            6, 13, 21, 5, 36, 13, 21, 21, fill="#6fbf4a", outline="#8fe36b"
        )
        self.logo_canvas.create_polygon(
            6, 13, 21, 21, 21, 36, 6, 28, fill="#7a5335", outline="#9a6b43"
        )
        self.logo_canvas.create_polygon(
            36, 13, 21, 21, 21, 36, 36, 28, fill="#5d3e27", outline="#7d5636"
        )

        title_col = ctk.CTkFrame(brand, fg_color="transparent")
        title_col.pack(side="left", fill="x")
        make_label(
            title_col,
            "MINECRAFT",
            font_family=self._font_family,
            size=10,
            weight="bold",
            text_color=ACCENT,
        ).pack(anchor="w")
        make_label(
            title_col,
            "启动器",
            font_family=self._font_family,
            size=20,
            weight="bold",
            text_color=TEXT,
        ).pack(anchor="w")
        make_label(
            title_col,
            f"LOCAL · v{APP_VERSION}",
            font_family=self._font_family,
            size=10,
            text_color=MUTED,
        ).pack(anchor="w")

        nav_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        nav_frame.pack(fill="x", padx=12, pady=(4, 12))
        nav_frame.grid_columnconfigure(0, weight=1)

        for row, (key, icon, label) in enumerate(NAV_ITEMS):
            row_box = ctk.CTkFrame(nav_frame, fg_color="transparent")
            row_box.grid(row=row, column=0, sticky="ew", pady=3)
            row_box.grid_columnconfigure(0, weight=1)

            btn = ctk.CTkButton(
                row_box,
                text=f"  {icon}   {label}",
                anchor="w",
                height=38,
                corner_radius=RADIUS_CONTROL,
                fg_color="transparent",
                hover_color=CARD_HOVER,
                text_color=MUTED,
                border_width=1,
                border_color=SIDEBAR,
                font=ctk.CTkFont(family=self._font_family, size=13, weight="bold"),
                cursor="hand2",
                command=lambda target=key: self.show_page(target),
            )
            btn.grid(row=0, column=0, sticky="ew")
            self._nav_buttons[key] = btn

            if key == "queue":
                self.queue_badge_label = ctk.CTkLabel(
                    row_box,
                    text="0",
                    width=24,
                    height=20,
                    corner_radius=RADIUS_BADGE,
                    fg_color=ACCENT,
                    text_color=ACCENT_TEXT,
                    font=ctk.CTkFont(family=self._font_family, size=10, weight="bold"),
                )
                self.queue_badge_label.grid(row=0, column=1, padx=(6, 4))
                self.queue_badge_label.grid_remove()

        bottom = ctk.CTkFrame(sidebar, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=14, pady=(8, 16))

        acct_card = make_card(bottom, fg_color=CARD, corner_radius=RADIUS_CONTROL)
        acct_card.pack(fill="x", pady=(0, 10))
        acct_inner = ctk.CTkFrame(acct_card, fg_color="transparent")
        acct_inner.pack(fill="x", padx=10, pady=8)
        make_label(
            acct_inner,
            "当前账户",
            font_family=self._font_family,
            size=10,
            text_color=MUTED,
        ).pack(anchor="w")
        self.sidebar_account_label = make_label(
            acct_inner,
            textvariable=self.sidebar_account_var,
            font_family=self._font_family,
            size=12,
            weight="bold",
            text_color=TEXT,
            anchor="w",
        )
        self.sidebar_account_label.pack(fill="x", pady=(2, 0))
        acct_card.bind("<Button-1>", lambda _e: self.show_page("launch"))
        self.sidebar_account_label.bind("<Button-1>", lambda _e: self.show_page("launch"))

        make_label(
            bottom,
            "外观主题",
            font_family=self._font_family,
            size=11,
            text_color=MUTED,
        ).pack(anchor="w", pady=(0, 4))
        self.theme_switch = ctk.CTkSegmentedButton(
            bottom,
            values=[APPEARANCE_LABELS[mode] for mode in APPEARANCE_MODES],
            variable=self.appearance_var,
            command=self._on_appearance_selected,
            height=30,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            selected_color=ACCENT_SOFT,
            selected_hover_color=SELECT_BG,
            unselected_color=CARD,
            unselected_hover_color=CARD_HOVER,
            text_color=TEXT,
            font=ctk.CTkFont(family=self._font_family, size=11, weight="bold"),
        )
        self.theme_switch.pack(fill="x", pady=(0, 8))

        make_label(
            bottom,
            "SHA-1 · 主机白名单",
            font_family=self._font_family,
            size=10,
            text_color=SUBTLE,
        ).pack(anchor="w")

    def _build_log_drawer(self, parent: ctk.CTkFrame) -> None:
        self.log_drawer = make_card(parent)
        self.log_drawer.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 14))
        self.log_drawer.grid_columnconfigure(0, weight=1)

        bar = ctk.CTkFrame(self.log_drawer, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=14, pady=8)
        bar.grid_columnconfigure(2, weight=1)

        make_label(
            bar,
            "运行日志",
            font_family=self._font_family,
            size=12,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        make_label(
            bar,
            textvariable=self.log_count_var,
            font_family=self._font_family,
            size=11,
            text_color=MUTED,
        ).grid(row=0, column=1, sticky="w", padx=(8, 12))
        make_label(
            bar,
            textvariable=self.log_preview_var,
            font_family=self._font_family,
            size=11,
            text_color=SUBTLE,
            anchor="w",
        ).grid(row=0, column=2, sticky="ew", padx=(0, 10))

        self.log_diagnose_button = make_button(
            bar,
            "崩溃诊断…",
            self._open_crash_diagnostics,
            font_family=self._font_family,
            width=88,
            height=28,
            font_size=11,
        )
        self.log_diagnose_button.grid(row=0, column=3, sticky="e", padx=(0, 6))
        self.log_clear_button = make_button(
            bar,
            "清空",
            self._clear_log,
            font_family=self._font_family,
            width=64,
            height=28,
            font_size=11,
        )
        self.log_clear_button.grid(row=0, column=4, sticky="e", padx=(0, 6))
        self.log_toggle_button = make_button(
            bar,
            "展开日志 ▾",
            self.toggle_log_drawer,
            font_family=self._font_family,
            width=96,
            height=28,
            font_size=11,
        )
        self.log_toggle_button.grid(row=0, column=5, sticky="e")

        self.log_drawer_body = ctk.CTkFrame(self.log_drawer, fg_color="transparent")
        self.log_drawer_body.grid_columnconfigure(0, weight=1)
        self.log_drawer_body.grid_rowconfigure(0, weight=1)

        self.log_text = ctk.CTkTextbox(
            self.log_drawer_body,
            height=165,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT,
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
            state="disabled",
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        configure_textbox_tags(self.log_text)
        # Collapsed by default so cards and version/content tables have max room.

    def toggle_log_drawer(self, expanded: bool | None = None) -> None:
        target = (not self._log_expanded) if expanded is None else bool(expanded)
        self._log_expanded = target
        if target:
            self.log_drawer_body.grid(
                row=1, column=0, sticky="nsew", padx=14, pady=(0, 12)
            )
            self.log_toggle_button.configure(text="收起日志 ▴")
            self.log_text.see("end")
        else:
            self.log_drawer_body.grid_remove()
            self.log_toggle_button.configure(text="展开日志 ▾")

    def show_page(self, name: str) -> None:
        if name not in self._pages:
            return
        self._current_page = name
        self._pages[name].tkraise()
        for key, btn in self._nav_buttons.items():
            if key == name:
                btn.configure(
                    fg_color=ACCENT_SOFT,
                    text_color=ACCENT,
                    border_color=ACCENT,
                )
            else:
                btn.configure(
                    fg_color="transparent",
                    text_color=MUTED,
                    border_color=SIDEBAR,
                )
        if name == "content":
            self.content_page.on_tab_shown()
        elif name == "queue":
            self.queue_page.refresh()

    def _on_appearance_selected(self, label: str) -> None:
        mode = LABEL_TO_APPEARANCE.get(label, normalize_appearance_mode(label))
        self.set_appearance_mode(mode, save=True)

    def set_appearance_mode(self, mode: str, *, save: bool = True) -> None:
        normalized = normalize_appearance_mode(mode)
        self.appearance_mode = normalized
        self.appearance_var.set(APPEARANCE_LABELS[normalized])
        ctk.set_appearance_mode(normalized)
        self.refresh_theme()
        if save:
            self._save_config()

    def refresh_theme(self) -> None:
        """Re-apply non-CTk widget colors (Canvas, ttk.Treeview, text tags) after mode change."""
        apply_ttk_styles(self, self._font_family)
        if hasattr(self, "logo_canvas"):
            self.logo_canvas.configure(bg=resolve_color(SIDEBAR))
        if hasattr(self, "log_text"):
            configure_textbox_tags(self.log_text)
        for page in (self.download_page, self.content_page, self.queue_page):
            if hasattr(page, "refresh_theme"):
                page.refresh_theme()
        for dialog in (
            self._version_dialog,
            self._cache_dialog,
            self._java_dialog,
            self._crash_dialog,
        ):
            if dialog is not None:
                try:
                    if dialog.winfo_exists() and hasattr(dialog, "refresh_theme"):
                        dialog.refresh_theme()
                except tk.TclError:
                    pass

    def update_queue_badge(self, snapshots=None) -> None:
        if not hasattr(self, "queue_badge_label"):
            return
        if snapshots is None:
            snapshots = self.task_queue.snapshots()
        active = sum(
            1 for item in snapshots if item.state in ("queued", "running", "cancelling")
        )
        paused = sum(1 for item in snapshots if item.state == "paused")
        pending = active + paused
        if pending > 0:
            self.queue_badge_label.configure(
                text=str(pending),
                fg_color=ACCENT if active else YELLOW,
                text_color=ACCENT_TEXT,
            )
            self.queue_badge_label.grid()
        else:
            self.queue_badge_label.grid_remove()

    # ------------------------------------------------------------------
    # Account actions
    # ------------------------------------------------------------------

    def _apply_account_state(self) -> None:
        account = self._ms_account
        if account is not None:
            self.account_var.set(f"微软账户：{account.name}")
            self.sidebar_account_var.set(f"微软 · {account.name}")
            self.username_var.set(account.name)
            self.username_entry.configure(state="disabled")
            self.ms_login_button.configure(state="disabled")
            self.ms_logout_button.configure(state="normal")
        else:
            self.account_var.set("离线账户")
            name = self.username_var.get().strip() or "离线"
            self.sidebar_account_var.set(f"离线 · {name}")
            self.username_entry.configure(state="normal")
            self.ms_login_button.configure(state="normal")
            self.ms_logout_button.configure(state="disabled")

    def _open_ms_login(self) -> None:
        if self._closing:
            return
        if self._ms_dialog is not None:
            try:
                if self._ms_dialog.winfo_exists():
                    self._ms_dialog.deiconify()
                    self._ms_dialog.lift()
                    self._ms_dialog.focus_set()
                    return
            except tk.TclError:
                pass
        initial = resolve_client_id(self.ms_client_id_var.get().strip())
        self._ms_dialog = MicrosoftLoginDialog(self, initial_client_id=initial)

    def _on_ms_login_success(
        self, account: MicrosoftAccount, client_id: str
    ) -> None:
        self._ms_account = account
        self._config["ms_client_id"] = client_id
        try:
            save_account(account)
        except LauncherError as exc:
            messagebox.showwarning(
                "登录成功，但令牌未保存",
                f"{exc}\n\n本次运行仍可使用该账户，下次启动需要重新登录。",
                parent=self,
            )
        self._apply_account_state()
        self._save_config()
        self._append_log(
            f"微软登录成功：{account.name}（{account.uuid}）。", "success"
        )

    def _logout_ms(self) -> None:
        if self._ms_account is None:
            return
        if not messagebox.askyesno(
            "退出微软登录",
            "退出后将以离线账户启动，并删除本机保存的微软令牌。\n确定退出吗？",
            parent=self,
        ):
            return
        try:
            clear_saved_account()
        except LauncherError as exc:
            messagebox.showerror("无法删除登录令牌", str(exc), parent=self)
            return
        self._ms_account = None
        self._config["account_type"] = "offline"
        self._apply_account_state()
        self._save_config()
        self._append_log("已退出微软登录，使用离线账户。", "muted")

    def _event_ms_account_refreshed(self, account: MicrosoftAccount) -> None:
        self._ms_account = account
        try:
            save_account(account)
        except LauncherError as exc:
            self._append_log(f"微软令牌刷新成功，但保存失败：{exc}", "warning")
        self._apply_account_state()
        self._append_log("微软登录已自动刷新。", "muted")

    # ------------------------------------------------------------------
    # Downloader helpers
    # ------------------------------------------------------------------

    def _dl_kind_key(self) -> str:
        label = self.dl_kind_var.get()
        for key, value in KIND_LABELS.items():
            if value == label:
                return key
        return "release"

    def _dl_loader_key(self) -> str:
        label = self.dl_loader_var.get()
        if label.startswith("Fabric"):
            return "fabric"
        if label.startswith("Forge"):
            return "forge"
        if label.startswith("NeoForge"):
            return "neoforge"
        if label.startswith("Quilt"):
            return "quilt"
        return "vanilla"

    def _dl_channel_key(self) -> str:
        label = self.dl_channel_var.get()
        if label.startswith("最新"):
            return "latest"
        if label.startswith("全部"):
            return "all"
        return "stable"

    def _threads_value(self) -> int:
        try:
            value = int(str(self.threads_var.get()).strip())
        except (TypeError, ValueError):
            value = 6
        return max(1, min(12, value))

    def _segments_value(self) -> int:
        try:
            value = int(str(self.segments_var.get()).strip())
        except (TypeError, ValueError):
            value = 4
        return max(0, min(16, value))

    def _open_version_manager(self) -> None:
        if self.root_info is None:
            messagebox.showwarning(
                "还没有选择目录",
                "请先选择游戏目录并等待版本扫描完成。",
                parent=self,
            )
            return
        if self._dl_busy:
            messagebox.showwarning(
                "下载 / 安装正在进行",
                "请等待当前下载或安装结束后再管理版本，"
                "避免删除正在写入的版本目录。",
                parent=self,
            )
            return
        if self._version_dialog is not None and self._version_dialog.winfo_exists():
            self._version_dialog.lift()
            self._version_dialog.focus_set()
            self._version_dialog.reload()
            return
        self._version_dialog = VersionManagerDialog(self)

    def _open_version_profile(self) -> None:
        if self.selected_version is None:
            messagebox.showwarning(
                "还没有选择版本",
                "请先选择游戏目录并等待版本扫描完成。",
                parent=self,
            )
            return
        if self._profile_dialog is not None:
            try:
                if self._profile_dialog.winfo_exists():
                    self._profile_dialog.deiconify()
                    self._profile_dialog.lift()
                    self._profile_dialog.focus_set()
                    return
            except tk.TclError:
                pass
            self._profile_dialog = None
        self._profile_dialog = VersionProfileDialog(
            self, self.selected_version, self._version_profile
        )

    def _on_version_profile_saved(self, profile: VersionProfile) -> None:
        self._version_profile = profile
        self._refresh_profile_badge()
        self._select_java_for_current_version()
        if self._java_manual or (profile.enabled and profile.java_path):
            self._update_java_hint()
        summary_id = self.selected_version.version_id if self.selected_version else ""
        if profile.enabled:
            self._append_log(f"已更新 {summary_id} 的独立配置：{profile.summary_text()}", "info")
        else:
            self._append_log(f"{summary_id} 已切换回全局启动配置。", "muted")

    def _refresh_profile_badge(self) -> None:
        if not hasattr(self, "profile_badge_label"):
            return
        text = self._version_profile.summary_text() if self.selected_version else ""
        self.profile_badge_var.set(text)
        if text:
            self.profile_badge_label.grid()
        else:
            self.profile_badge_label.grid_remove()

    def _open_cache_dialog(self) -> None:
        if self.process is not None or self._busy or self._dl_busy:
            messagebox.showwarning(
                "暂时不能清理缓存",
                "游戏正在运行、启动器正在启动游戏，或下载 / 安装仍在进行。\n"
                "请等待这些操作结束后再清理缓存，避免删除正在使用的临时文件。",
                parent=self,
            )
            return
        if self._cache_dialog is not None and self._cache_dialog.winfo_exists():
            self._cache_dialog.lift()
            self._cache_dialog.focus_set()
            self._cache_dialog.reload()
            return
        self._cache_dialog = CacheDialog(self)

    def _update_dl_source_hint(self) -> None:
        if not hasattr(self, "dl_source_combo"):
            return
        source = source_by_label(self.dl_source_var.get())
        self.dl_source_hint_var.set(f"当前源：{source.description}")
        values = [label for _id, label in source_labels()] or [""]
        self.dl_source_combo.configure(values=values)

    def _dl_set_root(self, root: GameRoot | None = None) -> GameRoot | None:
        if root is None:
            text = self.game_dir_var.get().strip().strip('"')
            if not text:
                messagebox.showwarning(
                    "还没有选择目录",
                    "请选择要安装 Minecraft 的目录（可以是空文件夹）。",
                    parent=self,
                )
                return None
            try:
                root = ensure_game_root(text)
            except LauncherError as exc:
                messagebox.showerror("目录不可用", str(exc), parent=self)
                return None
        self.root_info = root
        self.game_dir_var.set(str(root.root))
        return root

    def _dl_browse_dir(self) -> None:
        initial = self.game_dir_var.get().strip()
        if not initial or not Path(initial).exists():
            initial = str(Path.home())
        selected = filedialog.askdirectory(
            title="选择 Minecraft 安装目录（可为空文件夹）",
            initialdir=initial,
            mustexist=True,
        )
        if not selected:
            return
        try:
            root = ensure_game_root(selected)
        except LauncherError as exc:
            messagebox.showerror("目录不可用", str(exc), parent=self)
            return
        root = self._dl_set_root(root)
        if root is not None:
            self._append_log(f"下载目录：{root.root}", "info")
            self._dl_refresh_tree()

    def _dl_on_source_change(self, _event=None) -> None:
        self._update_dl_source_hint()
        self._dl_load_remote()

    def _dl_load_remote(self) -> None:
        root = self._dl_set_root()
        if root is None or self._dl_busy:
            return
        source = source_by_label(self.dl_source_var.get())
        self._dl_generation += 1
        generation = self._dl_generation
        self._dl_set_busy(True, "正在获取远程版本列表…")
        self._append_dl_log(f"下载源：{source.name}", "info")
        self._append_dl_log(f"安装目录：{root.root}", "muted")

        def worker() -> None:
            try:
                client = HttpClient(
                    source.allowed_hosts,
                    strict_redirects=source.strict_redirects,
                    timeout=10.0,
                    retries=1,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                manifest = load_manifest(
                    source,
                    client=client,
                    force=True,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                self._post("dl_manifest", generation, manifest)
            except Exception as exc:  # noqa: BLE001
                self._post("dl_error", generation, str(exc))

        threading.Thread(target=worker, daemon=True, name="remote-manifest").start()

    def _event_dl_manifest(self, generation: int, manifest: Manifest) -> None:
        if generation != self._dl_generation or self._closing:
            return
        self._remote_manifest = manifest
        self._remote_versions = manifest.versions
        self._dl_set_busy(False, "远程版本列表已加载")
        self._append_dl_log(
            f"获取到 {len(manifest.versions)} 个版本（最新正式版 "
            f"{manifest.latest_release or '-'}，最新快照 {manifest.latest_snapshot or '-'}）。",
            "success",
        )
        if manifest.from_cache:
            self._append_dl_log("当前使用本地缓存的版本清单。", "warning")
        self._dl_refresh_tree(select_default=True)
        if self._dl_selected_version_id() is None:
            self._dl_on_loader_change()

    def _dl_refresh_tree(self, select_default: bool = False) -> None:
        if not hasattr(self, "dl_tree"):
            return
        previous = self._dl_selected_version_id()
        self.dl_tree.delete(*self.dl_tree.get_children())
        kind = self._dl_kind_key()
        versions = filter_versions(self._remote_versions, kind)
        needle = self.dl_filter_var.get().strip().lower()
        if needle:
            versions = [item for item in versions if needle in item.id.lower()]
        self.dl_version_hint_var.set(
            f"{len(versions)} 个版本 · {KIND_LABELS.get(kind, kind)}"
        )
        installed_dir = self.root_info.versions_dir if self.root_info else None
        for version in versions:
            installed = bool(
                installed_dir
                and (installed_dir / version.id / f"{version.id}.json").is_file()
            )
            self.dl_tree.insert(
                "",
                "end",
                iid=version.id,
                values=(
                    version.id,
                    version.type_label,
                    version.date_text,
                    "已安装" if installed else "—",
                ),
                tags=("installed" if installed else "notinstalled",),
            )
        chosen = previous
        if chosen is None or not self.dl_tree.exists(chosen):
            chosen = None
            if select_default:
                preferred = (
                    self._remote_manifest.latest_release
                    if self._remote_manifest
                    else ""
                )
                if preferred and self.dl_tree.exists(preferred):
                    chosen = preferred
            if chosen is None and versions:
                chosen = versions[0].id
        if chosen is not None and self.dl_tree.exists(chosen):
            self.dl_tree.selection_set(chosen)
            self.dl_tree.focus(chosen)
            self.dl_tree.see(chosen)
            self._dl_on_version_select()
        elif not versions:
            self.dl_detail_var.set("没有匹配的版本")
            self.dl_status_var.set("没有匹配的版本")
            self._dl_clear_loader_builds()

    def _dl_selected_version_id(self) -> str | None:
        if not hasattr(self, "dl_tree"):
            return None
        selection = self.dl_tree.selection()
        return selection[0] if selection else None

    def _dl_selected_remote(self) -> RemoteVersion | None:
        version_id = self._dl_selected_version_id()
        if version_id is None:
            return None
        return next(
            (item for item in self._remote_versions if item.id == version_id), None
        )

    def _dl_on_version_select(self, _event=None) -> None:
        remote = self._dl_selected_remote()
        if remote is None:
            return
        self._dl_expected_version_id = remote.id
        installed = (
            self.root_info is not None
            and (self.root_info.versions_dir / remote.id / f"{remote.id}.json").is_file()
        )
        self.dl_detail_var.set(
            f"{remote.id} · {remote.type_label} · {remote.date_text} · "
            f"{'已安装' if installed else '未安装'}"
        )
        self._dl_on_loader_change()

    def _dl_clear_loader_builds(self) -> None:
        self._loader_builds = []
        self.dl_loader_version_combo.configure(values=[""], state="disabled")
        self.dl_loader_version_var.set("")
        self.dl_loader_hint_var.set("")

    def _dl_on_loader_change(self, _event=None) -> None:
        loader = self._dl_loader_key()
        if loader == "vanilla":
            self._dl_clear_loader_builds()
            self.dl_channel_combo.configure(state="disabled")
            self.dl_loader_hint_var.set("安装/补全所选原版游戏文件。")
            self._dl_update_expected()
            return
        self.dl_channel_combo.configure(state="readonly")
        self._dl_load_loader_versions(loader)

    def _dl_on_channel_change(self, _event=None) -> None:
        self._dl_populate_loader_versions()

    def _dl_load_loader_versions(self, loader: str) -> None:
        remote = self._dl_selected_remote()
        if remote is None or self.root_info is None:
            return
        source = source_by_label(self.dl_source_var.get())
        self._dl_generation += 1
        generation = self._dl_generation
        game_version = remote.id
        self.dl_loader_hint_var.set(f"正在获取 {loader} 版本列表…")
        self.dl_loader_version_combo.configure(values=[""], state="disabled")
        self.dl_loader_version_var.set("")

        def worker() -> None:
            try:
                client = HttpClient(
                    source.allowed_hosts,
                    strict_redirects=source.strict_redirects,
                    timeout=15.0,
                    retries=1,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                if loader == "fabric":
                    builds = fetch_fabric_loaders(
                        source,
                        game_version,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                elif loader == "quilt":
                    builds = fetch_quilt_loaders(
                        source,
                        game_version,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                elif loader == "neoforge":
                    builds = fetch_neoforge_builds(
                        source,
                        game_version,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                else:
                    catalog = load_forge_catalog(
                        source,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                    builds = forge_builds(catalog, game_version, "all")
                self._post("dl_builds", generation, loader, game_version, builds)
            except Exception as exc:  # noqa: BLE001
                self._post("dl_loader_error", generation, str(exc))

        threading.Thread(target=worker, daemon=True, name="loader-versions").start()

    def _event_dl_builds(
        self,
        generation: int,
        loader: str,
        game_version: str,
        builds: list[LoaderBuild],
    ) -> None:
        if generation != self._dl_generation or self._closing:
            return
        if self._dl_loader_key() != loader:
            return
        self._loader_builds = builds
        self._dl_populate_loader_versions()

    def _event_dl_loader_error(self, generation: int, message: str) -> None:
        if generation != self._dl_generation or self._closing:
            return
        self._dl_clear_loader_builds()
        self.dl_loader_hint_var.set(f"获取加载器版本失败：{message}")
        self._append_dl_log(message, "error")

    def _dl_populate_loader_versions(self) -> None:
        loader = self._dl_loader_key()
        if loader == "vanilla":
            return
        channel = self._dl_channel_key()
        builds = self._loader_builds
        filtered = select_loader_builds(builds, channel)
        builds = filtered or builds[:1]
        labels = [item.label for item in builds]
        self.dl_loader_version_combo.configure(
            values=labels or [""],
            state="readonly" if labels else "disabled",
        )
        if labels:
            self.dl_loader_version_var.set(labels[0])
            self.dl_loader_hint_var.set(
                f"{len(builds)} 个 {loader.title()} 版本可用于 "
                f"{self._dl_selected_remote().id if self._dl_selected_remote() else ''}"
            )
        else:
            self.dl_loader_version_var.set("")
            self.dl_loader_hint_var.set("该游戏版本没有匹配的加载器版本。")
        self._dl_update_expected()

    def _dl_selected_build(self) -> LoaderBuild | None:
        label = self.dl_loader_version_var.get()
        if not label:
            return None
        return next((item for item in self._loader_builds if item.label == label), None)

    def _dl_update_expected(self) -> None:
        loader = self._dl_loader_key()
        remote = self._dl_selected_remote()
        if remote is None:
            return
        if loader == "vanilla":
            self._dl_expected_version_id = remote.id
        else:
            build = self._dl_selected_build()
            self._dl_expected_version_id = build.version_id if build is not None else ""
        self.dl_loader_hint_var.set(
            "目标版本目录："
            + (
                f"versions/{self._dl_expected_version_id}"
                if self._dl_expected_version_id
                else "—"
            )
        )

    def _dl_verify(self) -> None:
        if self._dl_busy:
            return
        remote = self._dl_selected_remote()
        root = self._dl_set_root()
        if remote is None or root is None:
            messagebox.showwarning("还没有选择版本", "请先选择要检查的游戏版本。", parent=self)
            return
        source = source_by_label(self.dl_source_var.get())
        loader = self._dl_loader_key()
        build = self._dl_selected_build()
        self._dl_operation = "verify"
        self._dl_expected_version_id = (
            build.version_id if build is not None else remote.id
        )
        self._dl_set_busy(True, "正在检查文件完整性…")
        self._append_dl_log(
            f"检查完整性：{self._dl_expected_version_id}（"
            f"{'深度 SHA-1' if self.deep_verify_var.get() else '快速大小检查'}）",
            "info",
        )

        def worker() -> None:
            try:
                client = HttpClient(
                    source.allowed_hosts,
                    strict_redirects=source.strict_redirects,
                    timeout=15.0,
                    retries=1,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                try:
                    if loader == "fabric" and build is not None:
                        detail = selected_game_detail(
                            source, remote.id, client=client
                        )
                        plan = build_fabric_plan(
                            root,
                            source,
                            detail,
                            build,
                            client=client,
                            logger=lambda message, level="info": self._post(
                                "dl_log", message, level
                            ),
                        )
                    elif loader == "vanilla":
                        detail = selected_game_detail(
                            source, remote.id, client=client
                        )
                        plan = build_plan_from_detail(
                            root,
                            source,
                            detail,
                            client=client,
                            logger=lambda message, level="info": self._post(
                                "dl_log", message, level
                            ),
                        )
                    else:
                        plan = build_local_plan(
                            root, self._dl_expected_version_id, source
                        )
                except Exception as remote_exc:  # noqa: BLE001
                    installed = (
                        root.versions_dir
                        / self._dl_expected_version_id
                        / f"{self._dl_expected_version_id}.json"
                    ).is_file()
                    if not installed:
                        raise
                    self._post(
                        "dl_log",
                        f"远程元数据不可用，改用本地已安装文件检查：{remote_exc}",
                        "warning",
                    )
                    plan = build_local_plan(
                        root, self._dl_expected_version_id, source
                    )
                report = verify_plan(
                    plan,
                    deep=bool(self.deep_verify_var.get()),
                    progress=lambda progress: self._post("dl_progress", progress),
                )
                self._post("dl_verified", plan, report)
            except Exception as exc:  # noqa: BLE001
                self._post("dl_error", 0, str(exc))

        threading.Thread(target=worker, daemon=True, name="verify-worker").start()

    def _dl_install(self) -> None:
        if self._dl_busy:
            return
        remote = self._dl_selected_remote()
        root = self._dl_set_root()
        if remote is None or root is None:
            messagebox.showwarning("还没有选择版本", "请先选择要安装的游戏版本。", parent=self)
            return
        loader = self._dl_loader_key()
        build = self._dl_selected_build()
        if loader != "vanilla" and build is None:
            messagebox.showwarning(
                "还没有选择加载器版本",
                "请选择 Fabric/Forge 版本，或等待版本列表加载完成。",
                parent=self,
            )
            return
        if loader in ("forge", "neoforge"):
            loader_name = "Forge" if loader == "forge" else "NeoForge"
            proceed = messagebox.askyesno(
                f"{loader_name} 安装确认",
                f"{loader_name} 安装需要运行官方 {loader_name} 安装器，"
                "这会执行安装器内的官方代码。\n\n"
                "启动器会先通过所选下载源预取依赖并校验安装器；"
                "NeoForge 镜像可能没有官方 SHA-1，此时会做结构校验并在日志中提示。\n\n"
                "是否继续？",
                parent=self,
            )
            if not proceed:
                return
        source = source_by_label(self.dl_source_var.get())
        self._dl_operation = "install"
        self._dl_expected_version_id = (
            build.version_id if build is not None else remote.id
        )
        self._dl_cancel = threading.Event()
        self._dl_pause = PauseToken()
        self._dl_set_busy(True, "正在准备下载…")
        self.dl_progress.set(0)
        self._append_dl_log(
            f"开始安装：Minecraft {remote.id} / {loader}"
            + (f" / {build.version}" if build is not None else ""),
            "info",
        )
        self._append_dl_log(f"下载源：{source.name} · 目录：{root.root}", "muted")
        self._append_dl_log(
            f"文件并发：{self._threads_value()} · 大文件分段：{self._segments_value()}"
            "（分段仅用于 ≥8 MB 且支持 Range 的文件）",
            "muted",
        )
        java_text = self.java_var.get().strip()
        java_path = Path(java_text) if java_text else None
        cancel = self._dl_cancel
        pause = self._dl_pause
        threads = self._threads_value()
        segments = self._segments_value()

        def worker() -> None:
            try:
                client = HttpClient(
                    loader_allowed_hosts(source),
                    strict_redirects=False,
                    timeout=20.0,
                    retries=1,
                    segments=segments,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                outcome = install_selected(
                    root,
                    source,
                    remote.id,
                    loader=loader,
                    loader_version=build.version if build is not None else None,
                    loader_channel=self._dl_channel_key(),
                    java_path=java_path,
                    client=client,
                    logger=lambda message, level="info": self._post(
                        "dl_log", message, level
                    ),
                    progress=lambda progress: self._post("dl_progress", progress),
                    cancel=cancel,
                    pause=pause,
                    deep=bool(self.deep_verify_var.get()),
                    workers=threads,
                )
                self._post("dl_installed", outcome)
            except CancelledError:
                self._post("dl_cancelled")
            except Exception as exc:  # noqa: BLE001
                self._post("dl_error", 0, str(exc))

        threading.Thread(target=worker, daemon=True, name="install-worker").start()

    def _dl_cancel_operation(self) -> None:
        if self._dl_cancel is not None:
            self._dl_cancel.set()
            self.dl_status_var.set("正在取消…")
            self.dl_cancel_button.configure(state="disabled")
            self.dl_pause_button.configure(state="disabled")

    def _dl_toggle_pause(self) -> None:
        if self._dl_pause is None:
            return
        paused = self._dl_pause.toggle()
        self.dl_pause_button.configure(text="继续" if paused else "暂停")
        if paused:
            self.dl_status_var.set("已暂停；点击“继续”恢复下载")
            self._append_dl_log("下载已暂停，未完成分片会保留。", "warning")
        else:
            self.dl_status_var.set("正在继续下载…")
            self._append_dl_log("继续下载。", "info")

    def _dl_set_busy(self, busy: bool, text: str | None = None) -> None:
        self._dl_busy = busy
        state = "disabled" if busy else "normal"
        for widget in (
            self.dl_browse_button,
            self.dl_refresh_button,
            self.dl_verify_button,
            self.dl_install_button,
            self.enqueue_button,
            self.cache_button,
            self.threads_spin,
            self.segments_spin,
            self.manage_versions_button,
        ):
            widget.configure(state=state)
        self.dl_source_combo.configure(state="disabled" if busy else "readonly")
        self.dl_kind_combo.configure(state="disabled" if busy else "readonly")
        self.dl_loader_combo.configure(state="disabled" if busy else "readonly")
        if busy:
            self.dl_channel_combo.configure(state="disabled")
            self.dl_loader_version_combo.configure(state="disabled")
            self.dl_cancel_button.configure(
                state="normal" if self._dl_operation == "install" else "disabled"
            )
            self.dl_pause_button.configure(
                state="normal" if self._dl_operation == "install" else "disabled"
            )
        else:
            self._dl_cancel = None
            self._dl_pause = None
            self.dl_cancel_button.configure(state="disabled")
            self.dl_pause_button.configure(state="disabled", text="暂停")
            self._dl_on_loader_change_safe()
        if text:
            self.dl_status_var.set(text)
            self.dl_status_label.configure(text_color=MUTED if not busy else BLUE)
        if hasattr(self, "launch_button"):
            if busy:
                self.launch_button.configure(state="disabled")
            elif not self._busy and self.process is None:
                self.launch_button.configure(state="normal")

    def _dl_on_loader_change_safe(self) -> None:
        """Restore loader controls after an operation without network I/O."""
        if self._dl_loader_key() != "vanilla":
            self.dl_channel_combo.configure(state="readonly")
            if self._loader_builds:
                self.dl_loader_version_combo.configure(state="readonly")
        else:
            self.dl_channel_combo.configure(state="disabled")

    def _event_dl_progress(self, progress: Progress) -> None:
        if self._closing:
            return
        current = progress.current or progress.label
        if progress.phase.startswith("verify"):
            self.dl_status_var.set(
                f"检查文件 {progress.done_files}/{progress.total_files} · "
                f"{current[:60]}"
            )
        elif progress.phase == "download":
            speed_txt = format_speed(progress.speed_bps)
            if speed_txt == "—":
                speed_txt = progress.label or "0 B/s"
            eta_txt = format_eta(progress.eta_seconds)
            eta_part = f" · 剩 {eta_txt}" if eta_txt != "—" else ""
            if progress.total_bytes:
                percent = min(
                    100.0, progress.done_bytes * 100.0 / progress.total_bytes
                )
                self.dl_progress.set(
                    max(0.0, min(1.0, progress.done_bytes / progress.total_bytes))
                )
                self.dl_status_var.set(
                    f"下载 {percent:.1f}% · {progress.done_files}/{progress.total_files} · "
                    f"{speed_txt}{eta_part} · {current[:48]}"
                )
            else:
                self.dl_status_var.set(
                    f"下载 {progress.done_files}/{progress.total_files} · "
                    f"{speed_txt} · {current[:48]}"
                )
        else:
            self.dl_status_var.set(
                f"{progress.phase} {progress.done_files}/{progress.total_files} · "
                f"{current[:50]}"
            )

    def _event_dl_verified(self, plan, report) -> None:
        if self._closing:
            return
        self._dl_set_busy(False, "检查完成")
        self.dl_progress.set(1.0 if report.healthy else 0.0)
        self._append_dl_log(
            format_verify_report(report), "success" if report.healthy else "warning"
        )
        if report.healthy:
            self.dl_status_var.set("文件完整，无需补全")
            self.dl_status_label.configure(text_color=ACCENT)
            messagebox.showinfo(
                "完整性检查",
                f"版本 {plan.version_id} 的文件完整。\n\n"
                f"检查 {report.total} 个文件，健康 {report.ok} 个。",
                parent=self,
            )
        else:
            self.dl_status_var.set(
                f"缺少/损坏 {len(report.problematic)} 个文件，可点击“下载 / 补全”"
            )
            self.dl_status_label.configure(text_color=YELLOW)
            messagebox.showwarning(
                "发现缺失或损坏",
                f"版本 {plan.version_id} 需要补全。\n\n"
                f"缺失 {len(report.missing)} 个，损坏 {len(report.corrupt)} 个。\n"
                "点击“下载 / 补全”可自动修复。",
                parent=self,
            )

    def _event_dl_installed(self, outcome) -> None:
        if self._closing:
            return
        self._dl_set_busy(False, "安装完成")
        self.dl_progress.set(1.0)
        self.dl_status_label.configure(text_color=ACCENT)
        self._append_dl_log(
            format_verify_report(outcome.verify),
            "success" if outcome.healthy else "error",
        )
        if outcome.warnings:
            for warning in outcome.warnings:
                self._append_dl_log(warning, "muted")
        version_id = outcome.plan.version_id
        self._append_dl_log(
            f"安装结束：{version_id}，下载 {outcome.downloaded_files} 个文件，"
            f"{human_size(outcome.downloaded_bytes)}；"
            f"跳过 {outcome.skipped_files} 个已完整文件。",
            "success" if outcome.healthy else "warning",
        )
        if outcome.healthy:
            messagebox.showinfo(
                "安装完成",
                f"版本 {version_id} 已安装并通过校验。\n\n"
                f"下载 {outcome.downloaded_files} 个文件，"
                f"{human_size(outcome.downloaded_bytes)}。",
                parent=self,
            )
            self._preferred_version = version_id
            self._load_game_dir(str(self.root_info.root))
            self._dl_refresh_tree()
        else:
            messagebox.showwarning(
                "安装后仍有异常",
                f"版本 {version_id} 安装后仍有文件未通过校验。\n"
                "请查看运行日志，必要时重试。",
                parent=self,
            )

    def _event_dl_cancelled(self) -> None:
        if self._closing:
            return
        self._dl_set_busy(False, "已取消")
        self.dl_status_label.configure(text_color=YELLOW)
        self._append_dl_log(
            "操作已取消；本次下载的文件和未完成分片已删除。", "warning"
        )

    def _event_dl_error(self, generation: int, message: str) -> None:
        if self._closing:
            return
        if generation and generation != self._dl_generation:
            return
        self._dl_set_busy(False, "操作失败")
        self.dl_status_label.configure(text_color=RED)
        self._append_dl_log(message, "error")
        self._show_error_dialog("下载 / 安装失败", message)

    def _event_dl_log(self, message: str, level: str) -> None:
        if self._closing:
            return
        tag = (
            level
            if level in ("info", "muted", "success", "warning", "error", "command", "game")
            else "info"
        )
        self._append_dl_log(message, tag)

    def _append_dl_log(self, message: str, tag: str = "info") -> None:
        self._append_log(message, tag)

    def _clear_dl_log(self) -> None:
        self._clear_log()

    # ------------------------------------------------------------------
    # Event polling & unified log
    # ------------------------------------------------------------------

    def _post(self, event: str, *payload) -> None:
        self._queue.put((event, payload))

    def _poll_queue(self) -> None:
        if self._closing:
            return
        try:
            while True:
                event, payload = self._queue.get_nowait()
                handler = getattr(self, f"_event_{event}", None)
                if handler is not None:
                    try:
                        handler(*payload)
                    except Exception as exc:  # keep the UI alive
                        self._append_log(f"界面事件处理失败：{exc}", "error")
        except queue.Empty:
            pass
        self._poll_after_id = self.after(80, self._poll_queue)

    def _append_log(self, message: str, tag: str = "info") -> None:
        if not hasattr(self, "log_text"):
            return
        clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", str(message)).rstrip("\r\n")
        if not clean:
            return
        timestamp = time.strftime("%H:%M:%S")
        inner = getattr(self.log_text, "_textbox", self.log_text)
        self.log_text.configure(state="normal")
        inner.insert("end", f"[{timestamp}] ", "muted")
        inner.insert("end", clean + "\n", tag)
        line_count = int(inner.index("end-1c").split(".")[0])
        if line_count > 5000:
            inner.delete("1.0", "1000.0")
        self.log_text.configure(state="disabled")
        self.log_text.see("end")
        if hasattr(self, "_launcher_log_lines"):
            self._launcher_log_lines.append(f"[{timestamp}] [{tag}] {clean}")
        self._log_count += 1
        self.log_count_var.set(f"{self._log_count} 条")
        preview = clean.replace("\n", " ")
        if len(preview) > 90:
            preview = preview[:89] + "…"
        self.log_preview_var.set(f"[{timestamp}] {preview}")

    def _clear_log(self) -> None:
        if not hasattr(self, "log_text"):
            return
        inner = getattr(self.log_text, "_textbox", self.log_text)
        self.log_text.configure(state="normal")
        inner.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        if hasattr(self, "_launcher_log_lines"):
            self._launcher_log_lines.clear()
        self._log_count = 0
        self.log_count_var.set("0 条")
        self.log_preview_var.set("日志已清空")

    # ------------------------------------------------------------------
    # Download queue
    # ------------------------------------------------------------------

    def _queue_changed(self) -> None:
        """Called from queue worker threads; marshal to the UI thread."""
        self._post("queue_changed")

    def _queue_log(self, message: str, level: str = "info") -> None:
        self._post("dl_log", message, level)

    def _event_queue_changed(self) -> None:
        if self._closing:
            return
        snapshots = self.task_queue.snapshots()
        self.update_queue_badge(snapshots)
        if hasattr(self, "queue_page"):
            self.queue_page.refresh()

    def _open_queue_dialog(self) -> None:
        if self._closing:
            return
        self.show_page("queue")

    def _announce_restored_queue(self) -> None:
        if self._closing:
            return
        restored = self.task_queue.restored_count
        if restored:
            self._append_log(
                f"已从上次会话恢复 {restored} 个未完成的下载队列任务（已暂停），"
                "可在左侧“下载队列”页面继续。",
                "info",
            )
        for warning in self.task_queue.load_warnings:
            self._append_log(warning, "warning")

    def _build_content_http_client(
        self,
        source_id: str,
        segments: int,
        logger,
    ) -> HttpClient:
        key = str(self._config.get("curseforge_api_key", "")).strip()
        try:
            return get_content_source(
                source_id or "modrinth",
                api_key=key,
                logger=logger,
                segments=segments,
            ).client  # type: ignore[attr-defined]
        except LauncherError:
            return HttpClient(
                CONTENT_HOSTS,
                strict_redirects=False,
                timeout=20.0,
                retries=1,
                segments=segments,
                logger=logger,
            )

    def _build_queue_runner(
        self,
        kind: str,
        spec: dict,
        *,
        client=None,
        archive_plan=None,
    ):
        """Construct a validated queue runner from a persistable JSON spec."""
        if kind == "install":
            data = validate_install_spec(spec)
            source = get_source(data["source_id"])
            java_path = Path(data["java_path"]) if data["java_path"] else None

            def install_runner(context):
                root = ensure_game_root(Path(data["game_root"]))
                http_client = HttpClient(
                    loader_allowed_hosts(source),
                    strict_redirects=False,
                    timeout=20.0,
                    retries=1,
                    segments=data["segments"],
                    logger=lambda message: context.log(message, "muted"),
                )
                outcome = install_selected(
                    root,
                    source,
                    data["version_id"],
                    loader=data["loader"],
                    loader_version=data["loader_version"],
                    loader_channel=data["loader_channel"],
                    java_path=java_path,
                    client=http_client,
                    logger=lambda message, level="info": context.log(message, level),
                    progress=lambda progress: context.update(
                        done_bytes=progress.done_bytes,
                        total_bytes=progress.total_bytes,
                        files_done=progress.done_files,
                        files_total=progress.total_files,
                        message=progress.current or progress.label,
                    ),
                    cancel=context.cancel,
                    pause=context.pause,
                    deep=data["deep"],
                    workers=data["workers"],
                )
                healthy = bool(outcome.healthy)
                self._post("queue_install_done", outcome.plan.version_id, healthy)
                prefix = "安装完成" if healthy else "安装结束但校验异常"
                return TaskResult(
                    message=f"{prefix}：{outcome.plan.version_id}",
                    detail=f"{outcome.downloaded_files} 个文件 / "
                    f"{human_size(outcome.downloaded_bytes)}",
                )

            return install_runner

        if kind == "content":
            plan, segments = rebuild_content_plan(spec)

            def content_runner(context):
                http_client = client or self._build_content_http_client(
                    plan.project.source,
                    segments,
                    lambda message: context.log(message, "muted"),
                )
                outcome = install_content(
                    plan,
                    client=http_client,
                    progress=lambda written: context.update(
                        done_bytes=int(written),
                        total_bytes=int(plan.size),
                        message=plan.filename,
                    ),
                    cancel=context.cancel,
                    pause=context.pause,
                    confirmed=True,
                    logger=lambda message: context.log(message, "muted"),
                )
                self._post(
                    "queue_content_done",
                    plan.project.id,
                    str(plan.dest),
                    outcome.message,
                )
                return TaskResult(message=outcome.message, detail=str(plan.dest))

            return content_runner

        if kind == "modpack":
            mode = spec.get("mode") if isinstance(spec, dict) else None
            if mode == "online":
                data = parse_modpack_online_spec(spec)
                source = get_source(data["source_id"])

                def modpack_online_runner(context):
                    http_client = client or self._build_content_http_client(
                        data["project"].source,
                        data["segments"],
                        lambda message: context.log(message, "muted"),
                    )
                    outcome = download_and_install_launchable_modpack(
                        data["project"],
                        data["version"],
                        data["file"],
                        data["game_root"],
                        slug=data["project"].slug,
                        source=source,
                        client=http_client,
                        java_path=data["java_path"],
                        deep=data["deep"],
                        workers=data["workers"],
                        progress=lambda progress: context.update(
                            done_bytes=int(progress.downloaded),
                            total_bytes=int(progress.total),
                            message=str(progress.current or progress.phase),
                        ),
                        cancel=context.cancel,
                        pause=context.pause,
                        logger=lambda message: context.log(message, "muted"),
                    )
                    self._post(
                        "queue_modpack_done",
                        str(outcome.version_id or ""),
                        bool(outcome.launchable),
                        outcome.message,
                    )
                    return TaskResult(
                        message=outcome.message,
                        detail=str(outcome.instance_dir),
                    )

                return modpack_online_runner

            if mode == "archive":
                data = parse_modpack_archive_spec(spec)
                source = get_source(data["source_id"])

                def modpack_archive_runner(context):
                    plan_to_run = archive_plan
                    if plan_to_run is None:
                        index = read_mrpack(data["archive_path"])
                        plan_to_run = build_instance_plan(
                            index,
                            data["game_root"],
                            overwrite=data["overwrite"],
                            launch=data["launch"],
                        )
                    http_client = client or self._build_content_http_client(
                        "modrinth",
                        data["segments"],
                        lambda message: context.log(message, "muted"),
                    )
                    cf_key = str(self._config.get("curseforge_api_key", "")).strip()
                    outcome = install_instance(
                        plan_to_run,
                        confirmed=True,
                        source=source,
                        client=http_client,
                        java_path=data["java_path"],
                        deep=data["deep"],
                        workers=data["workers"],
                        progress=lambda progress: context.update(
                            done_bytes=int(progress.downloaded),
                            total_bytes=int(progress.total),
                            message=str(progress.current or progress.phase),
                        ),
                        cancel=context.cancel,
                        pause=context.pause,
                        logger=lambda message: context.log(message, "muted"),
                        curseforge_api_key=cf_key,
                    )
                    self._post(
                        "queue_modpack_done",
                        str(outcome.version_id or ""),
                        bool(outcome.launchable),
                        outcome.message,
                    )
                    return TaskResult(
                        message=outcome.message,
                        detail=str(outcome.instance_dir),
                    )

                return modpack_archive_runner

        raise ValueError(f"不支持的队列任务类型：{kind}")

    def _dl_enqueue_install(self) -> None:
        if self._closing or self._dl_busy:
            return
        remote = self._dl_selected_remote()
        root = self._dl_set_root()
        if remote is None or root is None:
            messagebox.showwarning("还没有选择版本", "请先选择要安装的游戏版本。", parent=self)
            return
        loader = self._dl_loader_key()
        build = self._dl_selected_build()
        if loader != "vanilla" and build is None:
            messagebox.showwarning(
                "还没有选择加载器版本",
                "请选择加载器版本，或等待版本列表加载完成。",
                parent=self,
            )
            return
        source = source_by_label(self.dl_source_var.get())
        java_text = self.java_var.get().strip()
        java_path = Path(java_text) if java_text else None
        threads = self._threads_value()
        segments = self._segments_value()
        deep = bool(self.deep_verify_var.get())
        channel = self._dl_channel_key()
        loader_version = build.version if build is not None else None
        title = f"安装 {remote.id}"
        if build is not None:
            title += f" / {build.label}"
        detail = str(root.root)
        spec = install_task_spec(
            game_root=root.root,
            source_id=source.id,
            version_id=remote.id,
            loader=loader,
            loader_version=loader_version,
            loader_channel=channel,
            java_path=java_path,
            deep=deep,
            workers=threads,
            segments=segments,
        )
        runner = self._build_queue_runner("install", spec)
        self.task_queue.add("install", title, detail, runner, spec=spec)
        self._append_dl_log(f"已加入下载队列：{title}", "info")
        self.dl_status_var.set("已加入下载队列；可在左侧“下载队列”页查看进度")

    def enqueue_content_install(
        self,
        plan,
        *,
        client=None,
        title: str = "",
        detail: str = "",
    ) -> None:
        """Queue a single content/mod download prepared by the content tab."""
        if self._closing:
            return
        task_title = title or f"下载 {plan.filename}"
        task_detail = detail or str(plan.dest)
        spec = content_task_spec(plan, segments=self._segments_value())
        runner = self._build_queue_runner("content", spec, client=client)
        self.task_queue.add("content", task_title, task_detail, runner, spec=spec)
        self._append_dl_log(f"已加入下载队列：{task_title}", "info")

    def enqueue_modpack_install(
        self,
        project,
        version,
        file,
        game_root,
        *,
        source,
        client,
        java_path=None,
        deep: bool = True,
        workers: int = 6,
    ) -> None:
        if self._closing:
            return
        task_title = f"安装整合包 {project.title} / {version.version_number}"
        spec = modpack_online_task_spec(
            project,
            version,
            file,
            game_root,
            source_id=source.id,
            java_path=java_path,
            deep=deep,
            workers=workers,
            segments=self._segments_value(),
        )
        runner = self._build_queue_runner("modpack", spec, client=client)
        self.task_queue.add("modpack", task_title, str(game_root), runner, spec=spec)
        self._append_dl_log(f"已加入下载队列：{task_title}", "info")

    def enqueue_archive_install(
        self,
        plan,
        *,
        source,
        client,
        java_path=None,
        deep: bool = True,
        workers: int = 6,
    ) -> None:
        if self._closing:
            return
        task_title = f"安装本地整合包 {plan.index.name} {plan.index.version_id}"
        spec = modpack_archive_task_spec(
            plan,
            source_id=source.id,
            java_path=java_path,
            deep=deep,
            workers=workers,
            segments=self._segments_value(),
        )
        runner = self._build_queue_runner(
            "modpack", spec, client=client, archive_plan=plan
        )
        self.task_queue.add(
            "modpack", task_title, str(plan.game_dir), runner, spec=spec
        )
        self._append_dl_log(f"已加入下载队列：{task_title}", "info")

    def _event_queue_install_done(self, version_id: str, healthy: bool) -> None:
        if self._closing:
            return
        tag = "success" if healthy else "warning"
        self._append_dl_log(
            f"队列安装完成：{version_id}"
            + ("" if healthy else "（仍有文件未通过校验）"),
            tag,
        )
        if healthy and self.root_info is not None:
            self._preferred_version = version_id
            self._load_game_dir(str(self.root_info.root))
            self._dl_refresh_tree()

    def _event_queue_content_done(
        self, project_id: str, dest: str, message: str
    ) -> None:
        if self._closing:
            return
        self._append_dl_log(f"队列内容下载完成：{message}", "success")
        try:
            self.content_page.refresh_context()
        except Exception:  # noqa: BLE001 - the tab may be closing
            pass

    def _event_queue_modpack_done(
        self, version_id: str, launchable: bool, message: str
    ) -> None:
        if self._closing:
            return
        self._append_dl_log(
            f"队列整合包安装完成：{message}",
            "success" if launchable else "warning",
        )
        if self.root_info is not None:
            if version_id:
                self._preferred_version = version_id
            self._load_game_dir(str(self.root_info.root))
            self._dl_refresh_tree()

    # ------------------------------------------------------------------
    # Status & Launch state
    # ------------------------------------------------------------------

    def _set_status(
        self, text: str, color: str | tuple[str, str] = MUTED
    ) -> None:
        self.status_var.set(text)
        self.status_label.configure(text_color=color)
        self.status_dot.configure(fg_color=color)

    def _set_busy(self, busy: bool, text: str | None = None) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.launch_button.configure(state=state)
        self.browse_game_button.configure(state=state)
        self.refresh_button.configure(state=state)
        self.version_profile_button.configure(state=state)
        self.manage_versions_button.configure(state=state)
        self.version_combo.configure(state="disabled" if busy else "readonly")
        self.browse_java_button.configure(state=state)
        self.auto_java_button.configure(state=state)
        self.java_manager_button.configure(state=state)
        if hasattr(self, "dl_install_button"):
            self.dl_install_button.configure(
                state="disabled" if busy or self._dl_busy else "normal"
            )
            if hasattr(self, "dl_verify_button"):
                self.dl_verify_button.configure(
                    state="disabled" if busy or self._dl_busy else "normal"
                )
        if hasattr(self, "cache_button"):
            self.cache_button.configure(
                state="disabled" if busy or self._dl_busy else "normal"
            )
        if busy:
            self.launch_button.configure(
                fg_color=CARD_ALT, text_color=MUTED, text="启动中…"
            )
        else:
            self.launch_button.configure(
                fg_color=ACCENT, text_color=ACCENT_TEXT, text="启动游戏"
            )
        if text:
            self._set_status(text)

    # ------------------------------------------------------------------
    # Configuration / directory loading
    # ------------------------------------------------------------------

    def _initial_load(self) -> None:
        if self.root_info is not None:
            return
        configured = str(self._config.get("game_dir", "")).strip()
        candidate = Path(configured) if configured else None
        if candidate is None or not candidate.exists():
            default = Path(os.environ.get("APPDATA", "")) / ".minecraft"
            if default.is_dir():
                candidate = default
        if candidate is not None and candidate.exists():
            self.game_dir_var.set(str(candidate))
            self._load_game_dir(candidate)
        else:
            self._set_status("等待选择游戏目录")
            self._append_log("启动器已就绪。", "success")
            self._append_log(
                "请选择包含 versions、libraries、assets 的游戏目录；"
                "支持版本隔离目录。",
                "muted",
            )
            if self._preferred_version:
                self._preferred_version = None

    def _browse_game_dir(self) -> None:
        initial = self.game_dir_var.get().strip()
        if not initial:
            initial = str(Path.home())
        selected = filedialog.askdirectory(
            title="选择 Minecraft 游戏目录",
            initialdir=initial,
            mustexist=True,
        )
        if selected:
            self.game_dir_var.set(selected)
            self._load_game_dir(selected)

    def _load_game_dir(self, path_text: str | Path) -> None:
        if self._busy or self.process is not None:
            return
        path_text = str(path_text).strip().strip('"')
        if not path_text:
            return
        try:
            root = normalize_game_root(path_text)
        except LauncherError as exc:
            self._set_status("游戏目录无效", RED)
            self._append_log(str(exc), "error")
            messagebox.showerror("游戏目录无效", str(exc), parent=self)
            return

        self.root_info = root
        self.game_dir_var.set(str(root.root))
        if self.selected_version is not None and not self._preferred_version:
            self._preferred_version = self.selected_version.version_id
        self.versions = []
        self.selected_version = None
        self.version_combo.configure(values=[""])
        self.version_var.set("")
        self._load_generation += 1
        generation = self._load_generation
        self._java_generation += 1
        self._set_busy(True, "正在扫描版本…")
        self._append_log(f"游戏目录：{root.root}", "info")
        if not root.assets_dir.is_dir():
            self._append_log("警告：未找到 assets 文件夹，启动时可能缺少资源。", "warning")

        def worker() -> None:
            try:
                versions = list_versions(root)
                self._post("versions_loaded", generation, root, versions)
                runtimes = discover_java(root.root)
                self._post("java_loaded", generation, root, runtimes)
            except Exception as exc:  # noqa: BLE001
                self._post("load_error", generation, str(exc))

        threading.Thread(target=worker, daemon=True, name="version-scan").start()

    def _refresh_versions(self) -> None:
        if self.root_info is not None:
            self._load_game_dir(str(self.root_info.root))
        else:
            self._load_game_dir(self.game_dir_var.get())

    def _event_load_error(self, generation: int, message: str) -> None:
        if generation != self._load_generation or self._closing:
            return
        self._set_busy(False, "加载失败")
        self._append_log(message, "error")
        messagebox.showerror("加载游戏目录失败", message, parent=self)

    def _event_versions_loaded(
        self, generation: int, root: GameRoot, versions: list[VersionSummary]
    ) -> None:
        if generation != self._load_generation or self._closing:
            return
        self.versions = versions
        labels = [version.label for version in versions]
        self.version_combo.configure(values=labels or [""])
        if not versions:
            self._set_busy(False, "未找到版本")
            self._append_log("versions 文件夹中没有可用版本。", "error")
            messagebox.showerror(
                "未找到版本",
                "没有扫描到可启动的版本。\n"
                "请确认 versions/<版本>/<版本>.json 和客户端 jar 存在。",
                parent=self,
            )
            return

        chosen: VersionSummary | None = None
        if self._preferred_version:
            chosen = next(
                (
                    item
                    for item in versions
                    if item.version_id == self._preferred_version
                    or item.folder_name == self._preferred_version
                ),
                None,
            )
            self._preferred_version = None
        if chosen is None:
            chosen = next(
                (
                    item
                    for item in versions
                    if item.version_type == "release" and item.jar_path is not None
                ),
                None,
            )
        if chosen is None:
            chosen = next(
                (item for item in versions if item.version_type == "release"),
                versions[0],
            )
        self.version_var.set(chosen.label)
        self.selected_version = chosen
        self._on_version_change()
        self._set_busy(False, "就绪")
        self._append_log(f"发现 {len(versions)} 个版本。", "success")
        self._append_log(f"已选择：{chosen.version_id}", "info")

    def _event_java_loaded(
        self, generation: int, root: GameRoot, runtimes: list[JavaRuntime]
    ) -> None:
        if generation != self._load_generation or self._closing:
            return
        self.java_runtimes = runtimes
        if not runtimes:
            self._append_log(
                "未检测到 Java。点击“获取 Java…”可选择下载、查看手动下载网址，"
                "或手动选择 java.exe。",
                "warning",
            )
            self.java_hint_var.set(
                "未检测到 Java；点击“获取 Java…”下载、查看官方下载网址或手动指定"
            )
            self.java_hint_label.configure(text_color=YELLOW)
            return
        self._append_log(
            "检测到 Java：" + "，".join(f"Java {item.major}" for item in runtimes),
            "muted",
        )
        if not self._java_manual:
            self._select_java_for_current_version()

    # ------------------------------------------------------------------
    # Version / Java selection
    # ------------------------------------------------------------------

    def _on_version_change(self, _value=None) -> None:
        if not self.versions:
            return
        label = self.version_var.get()
        summary = next((item for item in self.versions if item.label == label), None)
        if summary is None:
            return
        self.selected_version = summary
        profile, profile_warning = load_version_profile(summary)
        self._version_profile = profile
        if profile_warning:
            self._append_log(profile_warning, "warning")
        self._refresh_profile_badge()

        size_text = "未知"
        loader = "原版"
        isolated_text = "否"
        modified_text = "未知"
        if self.root_info is not None:
            try:
                details = version_details(self.root_info, summary)
                size_text = human_size(details.size_bytes)
                loader = details.loader
                isolated_text = details.isolation_text
                modified_text = details.modified_text
            except Exception:  # noqa: BLE001
                pass
        jar_state = "" if summary.jar_path else "  ·  客户端 jar 继承自父版本"
        self.version_hint_var.set(
            f"ID：{summary.version_id}  ·  类型：{summary.version_type or '未知'}  ·  "
            f"加载器：{loader}  ·  占用：{size_text}  ·  修改：{modified_text}  ·  "
            f"隔离：{isolated_text}{jar_state}"
        )
        self.version_hint_label.configure(text_color=MUTED)

        detected = has_isolated_game_data(summary)
        if not self._isolation_manual:
            self.isolation_var.set(detected)
        self._update_actual_game_dir()
        self._select_java_for_current_version()
        if self._java_manual:
            self._update_java_hint()

    def _on_isolation_toggle(self) -> None:
        self._isolation_manual = True
        self._update_actual_game_dir()

    def _update_actual_game_dir(self) -> None:
        if self.root_info is None or self.selected_version is None:
            self.game_dir_hint_var.set("实际游戏目录：—")
            return
        if self.isolation_var.get():
            game_dir = version_game_dir(self.selected_version)
            suffix = "（版本隔离）"
        else:
            game_dir = self.root_info.root
            suffix = "（游戏根目录）"
        self.game_dir_hint_var.set(f"实际游戏目录：{game_dir}  {suffix}")

    def _select_java_for_current_version(self) -> None:
        if self.root_info is None or self.selected_version is None:
            return
        self._java_generation += 1
        generation = self._java_generation
        root = self.root_info
        summary = self.selected_version
        runtimes = list(self.java_runtimes)

        def worker() -> None:
            try:
                loaded = load_merged_version(root, summary)
                required = required_java_major(loaded.data)
                chosen = pick_java(runtimes, required, root.root)
                self._post("java_selected", generation, summary.folder, required, chosen)
            except Exception:
                self._post("java_selected", generation, summary.folder, None, None)

        threading.Thread(target=worker, daemon=True, name="java-select").start()

    def _event_java_selected(
        self,
        generation: int,
        version_folder: Path,
        required: int | None,
        runtime: JavaRuntime | None,
    ) -> None:
        if generation != self._java_generation or self._closing:
            return
        if self.selected_version is None or self.selected_version.folder != version_folder:
            return
        self.required_java_major = required
        if runtime is not None and not self._java_manual:
            self._java_runtime = runtime
            self.java_var.set(str(runtime.path))
        self._update_java_hint()

        mismatched = required is not None and (
            runtime is None or runtime.major < required
        )
        if mismatched:
            key = (
                str(version_folder),
                required,
                runtime.major if runtime is not None else None,
            )
            if key != self._java_warning_key:
                self._java_warning_key = key
                detail = (
                    "未检测到可用 Java"
                    if runtime is None
                    else f"当前 Java {runtime.major} 低于要求的 Java {required}"
                )
                self._append_log(
                    f"此版本需要 Java {required}，{detail}。点击“获取 Java…”可下载"
                    "匹配运行时、选择安装位置、查看手动下载网址，或手动指定 java.exe。",
                    "warning",
                )
        else:
            self._java_warning_key = None

    def _update_java_hint(self) -> None:
        path_text = self.java_var.get().strip()
        if self._version_profile.enabled and self._version_profile.java_path:
            path_text = self._version_profile.java_path.strip()
        if not path_text:
            if self.required_java_major is not None:
                self.java_hint_var.set(
                    f"未选择 Java；此版本需要 Java {self.required_java_major}。"
                    "点击“获取 Java…”下载或查看手动下载网址"
                )
            else:
                self.java_hint_var.set(
                    "未选择 Java，请自动检测、手动浏览，或点击“获取 Java…”"
                )
            self.java_hint_label.configure(text_color=YELLOW)
            return

        runtime = self._java_runtime
        if runtime is None or str(runtime.path) != path_text:
            runtime = probe_java(path_text)
            if runtime is not None:
                self._java_runtime = runtime

        if runtime is None:
            self.java_hint_var.set(
                "无法运行该 Java，请检查路径；也可点击“获取 Java…”重新选择"
            )
            self.java_hint_label.configure(text_color=RED)
            return

        if self.required_java_major is None:
            self.java_hint_var.set(f"Java {runtime.version} · 未检测到版本要求")
            self.java_hint_label.configure(text_color=MUTED)
            return

        if runtime.major == self.required_java_major:
            self.java_hint_var.set(
                f"Java {runtime.version} · 与版本要求（Java {self.required_java_major}）匹配"
            )
            self.java_hint_label.configure(text_color=ACCENT)
        elif runtime.major < self.required_java_major:
            self.java_hint_var.set(
                f"Java {runtime.major} 过低，此版本建议 Java {self.required_java_major}；"
                "点击“获取 Java…”下载匹配运行时或查看手动下载网址"
            )
            self.java_hint_label.configure(text_color=RED)
        else:
            self.java_hint_var.set(
                f"Java {runtime.major} 高于建议的 Java {self.required_java_major}，"
                "可能仍可运行；也可点击“获取 Java…”安装匹配版本"
            )
            self.java_hint_label.configure(text_color=YELLOW)

    def _browse_java(self) -> None:
        selected = filedialog.askopenfilename(
            title="选择 java.exe",
            filetypes=[("Java executable", "java.exe"), ("All files", "*.*")],
        )
        if not selected:
            return
        self._java_manual = True
        self.java_var.set(selected)
        self._java_runtime = None
        self._update_java_hint()
        self._append_log(f"已选择 Java：{selected}", "muted")

        def worker() -> None:
            runtime = probe_java(selected)
            self._post("java_probed", selected, runtime)

        threading.Thread(target=worker, daemon=True, name="java-probe").start()

    def _event_java_probed(
        self, path_text: str, runtime: JavaRuntime | None
    ) -> None:
        if self._closing or self.java_var.get().strip() != path_text:
            return
        if runtime is None:
            self._java_runtime = None
            self._append_log("无法运行所选的 Java。", "error")
        else:
            self._java_runtime = runtime
            self._append_log(f"Java 可用：{runtime.version}", "success")
        self._update_java_hint()

    def _auto_java(self) -> None:
        if not self.java_runtimes:
            answer = messagebox.askyesno(
                "没有可用 Java",
                "没有自动检测到 Java。\n\n"
                "是否打开“Java 运行时管理”？\n"
                "你可以在那里选择安装位置、确认后再下载，"
                "或查看可自行下载的官方网址。",
                parent=self,
            )
            if answer:
                self._open_java_manager()
            return
        self._java_manual = False
        self._java_runtime = None
        self._select_java_for_current_version()
        self._append_log("正在自动选择匹配的 Java。", "muted")

    def _open_java_manager(self) -> None:
        if self._java_dialog is not None:
            try:
                if self._java_dialog.winfo_exists():
                    self._java_dialog.deiconify()
                    self._java_dialog.lift()
                    self._java_dialog.focus_force()
                    return
            except tk.TclError:
                pass
            self._java_dialog = None
        if self._busy or self.process is not None:
            messagebox.showinfo(
                "暂时无法打开",
                "游戏正在运行或启动器正在处理其他任务，请稍后再打开 Java 管理。",
                parent=self,
            )
            return
        self._java_dialog = JavaRuntimeDialog(self)

    def _event_java_dialog_event(self, kind: str, *payload) -> None:
        dialog = self._java_dialog
        if dialog is None or self._closing:
            return
        try:
            dialog.handle_event(kind, *payload)
        except tk.TclError:
            pass
        except Exception as exc:  # keep the main window alive
            self._append_log(f"Java 管理界面事件失败：{exc}", "error")

    def _remind_missing_java(self, reason: str) -> None:
        required = self.required_java_major
        need = (
            f"此版本建议 Java {required}" if required else "未检测到 Java 版本要求"
        )
        answer = messagebox.askyesnocancel(
            "缺少可用的 Java",
            f"{reason}\n\n{need}，当前无法直接启动。\n\n"
            "是：打开“Java 运行时管理”（可选择安装位置、确认后下载，"
            "或查看手动下载网址）\n"
            "否：手动选择已有的 java.exe\n"
            "取消：返回启动页",
            parent=self,
        )
        if answer is True:
            self._open_java_manager()
        elif answer is False:
            self._browse_java()

    # ------------------------------------------------------------------
    # Launch
    # ------------------------------------------------------------------

    def _launch(self) -> None:
        if self._busy or self.process is not None:
            return
        if self.root_info is None or self.selected_version is None:
            messagebox.showwarning(
                "还没有选择版本",
                "请先选择游戏目录，并等待版本扫描完成。",
                parent=self,
            )
            return

        try:
            entry_root = normalize_game_root(self.game_dir_var.get())
        except LauncherError as exc:
            messagebox.showerror("游戏目录无效", str(exc), parent=self)
            return
        if entry_root.root != self.root_info.root:
            self._load_game_dir(entry_root.root)
            messagebox.showinfo(
                "正在加载新目录",
                "检测到游戏目录已修改，正在重新扫描版本。\n"
                "扫描完成后请再次点击“启动游戏”。",
                parent=self,
            )
            return

        account = self._ms_account
        try:
            username = validate_username(
                account.name if account is not None else self.username_var.get()
            )
        except LauncherError as exc:
            messagebox.showerror("玩家名无效", str(exc), parent=self)
            return
        try:
            default_memory = int(self.memory_var.get())
            if not 512 <= default_memory <= 65536:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "内存设置无效", "内存需为 512 到 65536 之间的整数 MB。", parent=self
            )
            return

        active_profile = (
            self._version_profile if self._version_profile.enabled else VersionProfile()
        )
        memory = (
            active_profile.memory_mb
            if active_profile.memory_mb is not None
            else default_memory
        )
        java_text = active_profile.java_path.strip() or self.java_var.get().strip()
        if not java_text:
            self._remind_missing_java("还没有选择 Java。")
            return
        java_path = Path(java_text)
        if not java_path.is_file():
            self._remind_missing_java(f"找不到 Java：\n{java_path}")
            return
        runtime = (
            self._java_runtime
            if self._java_runtime is not None
            and str(self._java_runtime.path) == java_text
            else probe_java(java_path)
        )
        if runtime is None:
            self._remind_missing_java(f"无法运行所选 Java：\n{java_path}")
            return
        if (
            self.required_java_major is not None
            and runtime.major < self.required_java_major
        ):
            answer = messagebox.askyesnocancel(
                "Java 版本过低",
                f"此版本建议 Java {self.required_java_major}，"
                f"当前选择的是 Java {runtime.major}，直接启动很可能失败。\n\n"
                "是：打开“Java 运行时管理”，下载或选择匹配的 Java\n"
                "否：仍然用当前 Java 尝试启动\n"
                "取消：返回启动页",
                parent=self,
            )
            if answer is None:
                return
            if answer is True:
                self._open_java_manager()
                return
            self._append_log(
                f"用户选择继续使用 Java {runtime.major}（建议 Java "
                f"{self.required_java_major}）。",
                "warning",
            )
        elif (
            self.required_java_major is not None
            and runtime.major > self.required_java_major
        ):
            self._append_log(
                f"提示：Java {runtime.major} 高于建议的 Java "
                f"{self.required_java_major}，若启动失败请改用匹配版本。",
                "warning",
            )

        try:
            options = resolve_profile_launch_options(
                username=username,
                default_java_path=Path(self.java_var.get().strip() or java_text),
                default_memory_mb=default_memory,
                isolated=bool(self.isolation_var.get()),
                profile=self._version_profile,
                account=account,
            )
        except LauncherError as exc:
            messagebox.showerror("版本设置无效", str(exc), parent=self)
            return

        self._user_terminated = False
        self._launch_started_at = time.time()
        self._launch_game_lines.clear()
        self._last_crash_report = None
        self._apply_account_state()
        self._save_config()
        self._set_busy(True, "正在准备启动…")
        account_text = (
            f"微软账户：{username}" if account is not None else f"玩家：{username}"
        )
        self._append_log(
            f"准备启动 {self.selected_version.version_id}"
            f"（{account_text}，内存：{options.memory_mb} MB）",
            "info",
        )
        if active_profile.enabled:
            self._append_log(active_profile.summary_text(), "muted")
        root = self.root_info
        summary = self.selected_version

        def worker() -> None:
            plan: LaunchPlan | None = None
            launch_options = options
            try:
                runtime_inner = probe_java(java_path)
                if runtime_inner is None:
                    raise LauncherError(f"无法运行 Java：{java_path}")
                self._post("java_runtime", runtime_inner)
                if (
                    self.required_java_major is not None
                    and runtime_inner.major != self.required_java_major
                ):
                    self._post(
                        "log",
                        f"警告：当前 Java {runtime_inner.major} 与建议的 Java "
                        f"{self.required_java_major} 不一致，若启动失败请更换 Java。",
                        "warning",
                    )
                if launch_options.account is not None:
                    self._post("log", "正在检查微软登录状态…", "muted")
                    fresh = ensure_account_fresh(
                        launch_options.account, HttpAuthTransport()
                    )
                    if fresh != launch_options.account:
                        launch_options = replace(launch_options, account=fresh)
                        self._post("ms_account_refreshed", fresh)
                if self._closing:
                    return
                plan = build_launch_plan(root, summary, launch_options)
                self._post("plan", plan)
                if self._closing:
                    cleanup_plan(plan)
                    return
                process = start_game(plan)
                self._post("started", plan, process)
                if process.stdout is not None:
                    for line in process.stdout:
                        self._post("game_log", line)
                code = process.wait()
                self._post("game_exit", code, plan)
            except Exception as exc:  # noqa: BLE001
                if plan is not None:
                    cleanup_plan(plan)
                self._post("launch_error", str(exc))
            finally:
                self._post("worker_done")

        threading.Thread(target=worker, daemon=True, name="launch-worker").start()

    def _event_log(self, message: str, level: str = "info") -> None:
        if self._closing:
            return
        tag = (
            level
            if level in ("info", "muted", "success", "warning", "error", "command", "game")
            else "info"
        )
        self._append_log(message, tag)

    def _event_java_runtime(self, runtime: JavaRuntime) -> None:
        self._java_runtime = runtime

    def _event_plan(self, plan: LaunchPlan) -> None:
        self._append_log(f"游戏目录：{plan.game_dir}", "muted")
        self._append_log(f"资源目录：{plan.assets_dir}", "muted")
        command_line = plan.command_line
        command_line = re.sub(
            r"(--accessToken(?:=|\s+))(\S+)", r"\1<redacted>", command_line
        )
        if len(command_line) > 5000:
            command_line = command_line[:5000] + " …"
        self._append_log("启动命令：" + command_line, "command")
        for warning in plan.warnings:
            self._append_log(warning, "warning")

    def _event_started(
        self, plan: LaunchPlan, process: subprocess.Popen[str]
    ) -> None:
        self.process = process
        self._active_plan = plan
        self._set_busy(True, "游戏运行中")
        self.launch_button.configure(text="游戏运行中", state="disabled")
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.configure(state="normal", text="结束游戏")
            self.stop_game_button.grid()
        self._append_log("游戏进程已启动。", "success")

    def _stop_game(self) -> None:
        proc = self.process
        if proc is None or proc.poll() is not None:
            return
        if not messagebox.askyesno(
            "结束游戏进程",
            "确定要强制结束当前正在运行的游戏进程吗？未保存的世界进度可能会丢失。",
            parent=self,
        ):
            return
        self._user_terminated = True
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.configure(state="disabled", text="正在结束…")
        self._set_status("正在结束游戏…", YELLOW)
        self._append_log("正在请求结束游戏进程…", "warning")

        def worker() -> None:
            clean = stop_game(proc, timeout=3.0)
            self._post(
                "log",
                "游戏进程已结束。" if clean else "游戏进程已强行终止。",
                "warning",
            )

        threading.Thread(target=worker, daemon=True, name="stop-game").start()

    def _current_username(self) -> str:
        if self._ms_account is not None and self._ms_account.name:
            return self._ms_account.name
        if hasattr(self, "username_var"):
            return self.username_var.get().strip()
        return ""

    def _current_secrets(self) -> list[str]:
        secrets: list[str] = []
        if self._ms_account is not None:
            for item in (
                self._ms_account.access_token,
                self._ms_account.refresh_token,
                self._ms_account.client_id,
                self._ms_account.xuid,
            ):
                if item:
                    secrets.append(item)
        for key in ("ms_client_id", "curseforge_api_key"):
            val = str(self._config.get(key, "") or "").strip()
            if val:
                secrets.append(val)
        env_user = os.environ.get("USERNAME", "").strip()
        if env_user:
            secrets.append(env_user)
        return secrets

    def _resolve_current_game_dir(self) -> Path | None:
        if self.selected_version is not None and bool(self.isolation_var.get()):
            return version_game_dir(self.selected_version)
        if self.root_info is not None:
            return self.root_info.root
        raw = self.game_dir_var.get().strip() if hasattr(self, "game_dir_var") else ""
        if not raw:
            return None
        try:
            return normalize_game_root(raw).root
        except LauncherError:
            candidate = Path(raw).expanduser()
            return candidate if candidate.is_dir() else None

    def _export_crash_bundle(self, report: CrashReport, destination: Path) -> Path:
        profile_snapshot = (
            self._version_profile.to_dict()
            if hasattr(self, "_version_profile") and self._version_profile.enabled
            else None
        )
        return export_diagnostic_bundle(
            report,
            destination,
            launcher_log_lines=list(self._launcher_log_lines),
            config_snapshot=dict(self._config),
            profile_snapshot=profile_snapshot,
            extra_secrets=self._current_secrets(),
            username=self._current_username(),
        )

    def _open_crash_diagnostics(
        self, report: CrashReport | None = None
    ) -> CrashDiagnosticsDialog | None:
        if self._closing:
            return None
        target_report = report
        if target_report is None:
            current_dir = self._resolve_current_game_dir()
            current_ver = (
                self.selected_version.version_id if self.selected_version else ""
            )
            if (
                self._last_crash_report is not None
                and self._last_crash_report.game_dir == current_dir
                and self._last_crash_report.version_id == current_ver
            ):
                target_report = self._last_crash_report
            else:
                target_report = diagnose_crash(
                    game_dir=current_dir,
                    version_id=current_ver,
                    log_lines=list(self._launch_game_lines),
                    java_path=self.java_var.get().strip(),
                    required_java_major=self.required_java_major,
                    detected_java_major=(
                        self._java_runtime.major if self._java_runtime is not None else None
                    ),
                    extra_secrets=self._current_secrets(),
                    username=self._current_username(),
                )
        if self._crash_dialog is not None:
            try:
                if self._crash_dialog.winfo_exists():
                    self._crash_dialog._on_close()
            except tk.TclError:
                pass
            self._crash_dialog = None
        self._crash_dialog = CrashDiagnosticsDialog(self, target_report)
        return self._crash_dialog

    def _event_game_log(self, line: str) -> None:
        text = line.rstrip("\r\n")
        if not text:
            return
        self._launch_game_lines.append(text)
        tag = "warning" if re.search(r"\bWARN\b|警告", text) else "game"
        if re.search(r"\bERROR\b|Exception|错误", text):
            tag = "error"
        self._append_log(text, tag)

    def _event_game_exit(self, code: int, plan: LaunchPlan) -> None:
        cleanup_plan(plan)
        self.process = None
        self._active_plan = None
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.grid_remove()
        self._set_busy(False)
        if self._user_terminated:
            self._user_terminated = False
            self._set_status("已手动结束游戏", YELLOW)
            self._append_log(f"游戏进程已由用户结束（退出代码 {code}）。", "warning")
        elif code == 0:
            self._set_status("游戏已正常退出", ACCENT)
            self._append_log("游戏进程已退出（代码 0）。", "success")
        else:
            self._set_status(f"游戏异常退出（代码 {code}）", RED)
            self._append_log(f"游戏进程已退出，退出代码：{code}。", "error")
            detected_major = (
                self._java_runtime.major if self._java_runtime is not None else None
            )
            report = diagnose_crash(
                game_dir=plan.game_dir,
                exit_code=code,
                version_id=plan.version_id,
                log_lines=list(self._launch_game_lines),
                since_epoch=self._launch_started_at,
                java_path=plan.java_path,
                required_java_major=self.required_java_major,
                detected_java_major=detected_major,
                extra_secrets=self._current_secrets(),
                username=self._current_username(),
            )
            self._last_crash_report = report
            self._append_log(f"崩溃自动诊断：{report.summary}", "warning")
            if not self._closing:
                self._open_crash_diagnostics(report=report)

    def _event_launch_error(self, message: str) -> None:
        self.process = None
        self._active_plan = None
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.grid_remove()
        self._user_terminated = False
        self._set_busy(False, "启动失败")
        self._append_log(message, "error")
        if not self._closing:
            self._show_error_dialog("启动失败", message)

    def _show_error_dialog(self, title: str, message: str) -> None:
        """Show a copyable, scrollable error modal."""
        dialog = ctk.CTkToplevel(self)
        dialog.title(title)
        dialog.configure(fg_color=BG)
        dialog.minsize(560, 280)
        dialog.transient(self)
        dialog.grab_set()
        apply_window_icon(dialog, resource_path)

        header = ctk.CTkFrame(dialog, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(16, 10))
        make_label(
            header,
            title,
            font_family=self._font_family,
            size=16,
            weight="bold",
            text_color=RED,
        ).pack(side="left")

        details = ctk.CTkTextbox(
            dialog,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT,
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="char",
            corner_radius=RADIUS_CONTROL,
        )
        details.pack(fill="both", expand=True, padx=20)
        details.insert("1.0", message)
        details.configure(state="disabled")

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=20, pady=14)

        def copy_message() -> None:
            self.clipboard_clear()
            self.clipboard_append(message)

        def close_dialog() -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        make_button(
            buttons,
            "复制错误信息",
            copy_message,
            font_family=self._font_family,
        ).pack(side="left")
        make_button(
            buttons,
            "关闭",
            close_dialog,
            primary=True,
            font_family=self._font_family,
        ).pack(side="right")

        center_toplevel(dialog, self, 760, 430)
        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        dialog.wait_window()

    def _event_worker_done(self) -> None:
        if self._closing:
            return
        if self.process is None and not self._busy:
            self._set_busy(False)

    # ------------------------------------------------------------------
    # Shutdown / errors
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        if self.process is not None:
            if not messagebox.askyesno(
                "游戏正在运行",
                "游戏仍在运行。退出启动器不会关闭游戏，确定退出吗？",
                parent=self,
            ):
                return
        elif self._busy:
            if not messagebox.askyesno(
                "启动器正在工作",
                "启动器正在准备或启动游戏，确定退出吗？",
                parent=self,
            ):
                return
        elif self._dl_busy:
            if not messagebox.askyesno(
                "下载 / 安装正在进行",
                "下载或安装仍在进行。退出会中断操作，确定退出吗？",
                parent=self,
            ):
                return
            if self._dl_cancel is not None:
                self._dl_cancel.set()
            deadline = time.monotonic() + 5.0
            while self._dl_busy and time.monotonic() < deadline:
                try:
                    self.update()
                except tk.TclError:
                    break
                time.sleep(0.1)
        elif any(
            item.state in ("queued", "running", "cancelling")
            for item in self.task_queue.snapshots()
        ):
            if not messagebox.askyesno(
                "下载队列仍在工作",
                "下载队列中还有任务在等待或执行。退出会暂停并保存未完成队列，"
                "下次启动可在“下载队列”页面继续，确定退出吗？",
                parent=self,
            ):
                return
            self.task_queue.stop(timeout=5.0, preserve_pending=True)
        elif self.content_page.busy:
            if not messagebox.askyesno(
                "内容下载正在进行",
                "内容下载或安装仍在进行。退出会中断操作，确定退出吗？",
                parent=self,
            ):
                return
        self.task_queue.stop(timeout=3.0, preserve_pending=True)
        self.content_page.shutdown()
        self._save_config()
        self._closing = True
        if getattr(self, "_poll_after_id", None) is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
        self.destroy()

    def _on_tk_exception(self, exc_type, exc_value, exc_traceback) -> None:
        self._append_log(f"界面异常：{exc_type.__name__}: {exc_value}", "error")


def main() -> None:
    app = LauncherApp()
    app.mainloop()
