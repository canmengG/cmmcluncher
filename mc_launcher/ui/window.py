"""Modern CustomTkinter main window for the local Minecraft launcher."""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from .. import APP_NAME, APP_VERSION
from ..core.content import (
    DependencyPolicy,
    clamp_dep_max_depth,
    normalize_dep_optional_mode,
    normalize_dep_required_mode,
)
from ..core.diagnostics import (
    CrashReport,
)
from ..core.errors import LauncherError
from ..core.loaders import (
    ForgeCatalog,
    LoaderBuild,
)
from ..core.manifest import (
    KIND_LABELS,
    Manifest,
    RemoteVersion,
)
from ..core.memory import (
    MemoryOptimizationResult,
    SystemMemoryInfo,
    detect_system_memory,
    is_modded_loader,
    memory_warning_text,
    optimize_system_memory,
    recommend_memory_mb,
)
from ..core.mirrors import (
    DEFAULT_SOURCE_ID,
    get_source,
    source_labels,
)
from ..core.models import (
    GameRoot,
    JavaRuntime,
    LaunchPlan,
    MicrosoftAccount,
    VersionSummary,
)
from ..core.msauth import (
    clear_saved_account,
    load_saved_account,
    save_account,
)
from ..core.profiles import (
    DEFAULT_LAUNCH_PRESET,
    GlobalLaunchSettings,
    VersionProfile,
    normalize_launch_preset,
)
from ..core.settings import (
    auto_check_updates_enabled,
    auto_java_enabled,
    ignored_update_version,
    memory_optimize_on_launch_enabled,
    resolve_client_id,
)
from ..core.taskqueue import (
    TaskQueue,
    queue_state_path,
)
from ..core.updates import (
    ENV_DISABLE_UPDATE_CHECK,
    UpdateCheckResult,
    check_for_updates,
)
from .dialogs import (
    CacheDialog,
    CrashDiagnosticsDialog,
    JavaRuntimeDialog,
    MicrosoftLoginDialog,
    UpdateDialog,
    VersionManagerDialog,
    VersionProfileDialog,
)
from .pages import ContentPage, DownloadPage, LaunchPage, QueuePage, SettingsPage
from .pages.settings_page import (
    LABEL_TO_OPTIONAL_MODE,
    LABEL_TO_PRESET,
    LABEL_TO_REQUIRED_MODE,
    OPTIONAL_MODE_LABELS,
    PRESET_LABELS,
    REQUIRED_MODE_LABELS,
)
from .theme import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_TEXT,
    APPEARANCE_LABELS,
    APPEARANCE_MODES,
    BG,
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
    choose_font,
    configure_textbox_tags,
    make_button,
    make_card,
    make_label,
    normalize_appearance_mode,
    resolve_color,
    resource_path,
)
from .controllers import (
    DownloadControllerMixin,
    LaunchControllerMixin,
    QueueControllerMixin,
)

__all__ = ["LauncherApp", "main", "resource_path"]

NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("launch", "▶", "启动游戏"),
    ("download", "⬇", "下载 / 安装"),
    ("content", "◈", "内容 / 资源"),
    ("queue", "≡", "下载队列"),
    ("settings", "⚙", "设置"),
)


class LauncherApp(
    DownloadControllerMixin,
    QueueControllerMixin,
    LaunchControllerMixin,
    ctk.CTk,
):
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
        self._java_choice_map: dict[str, Path] = {}
        self._memory_optimizing = False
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
        self._forge_catalog: ForgeCatalog | None = None
        self._loader_builds: list[LoaderBuild] = []
        self._dl_generation = 0
        self._dl_busy = False
        self._dl_expected_version_id = ""
        self._version_dialog: VersionManagerDialog | None = None
        self._profile_dialog: VersionProfileDialog | None = None
        self._version_profile: VersionProfile = VersionProfile()
        self._system_memory: SystemMemoryInfo | None = detect_system_memory()
        self._current_version_loader: str = "原版"
        self._user_terminated = False
        self._launch_started_at: float | None = None
        self._launch_game_lines: deque[str] = deque(maxlen=2000)
        self._launcher_log_lines: deque[str] = deque(maxlen=2000)
        self._last_crash_report: CrashReport | None = None
        self._crash_dialog: CrashDiagnosticsDialog | None = None
        self._cache_dialog: CacheDialog | None = None
        self._java_dialog: JavaRuntimeDialog | None = None
        self._update_dialog: UpdateDialog | None = None
        self._latest_update_result: UpdateCheckResult | None = None
        self._update_after_id: str | None = None
        self._update_checking = False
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
        if auto_check_updates_enabled() and os.environ.get(ENV_DISABLE_UPDATE_CHECK) != "1":
            self._update_after_id = self.after(2000, self._schedule_startup_update_check)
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
            "auto_java": bool(self.auto_java_var.get()),
            "java_manual": not bool(self.auto_java_var.get()),
            "java_runtime_dir": str(self._config.get("java_runtime_dir", "")),
            "java_component": str(self._config.get("java_component", "")),
            "memory_mb": self.memory_var.get().strip(),
            "isolated": bool(self.isolation_var.get()),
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
            "auto_check_updates": bool(self._config.get("auto_check_updates", True)),
            "ignored_update_version": str(
                self._config.get("ignored_update_version", "")
            ).strip(),
            "launch_preset": self.current_launch_preset_id(),
            "auto_memory": bool(self.auto_memory_var.get()),
            "memory_optimize_on_launch": bool(self.memory_optimize_on_launch_var.get()),
            "global_jvm_args": self.global_jvm_args_var.get().strip(),
            "dep_required_mode": self.current_dep_required_mode(),
            "dep_optional_mode": self.current_dep_optional_mode(),
            "auto_select_best_version": bool(self.auto_select_best_version_var.get()),
            "dep_max_depth": self.current_dep_max_depth(),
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
        self.auto_java_var = tk.BooleanVar(value=auto_java_enabled(self._config))
        self.java_choice_var = tk.StringVar(value="")
        self.memory_var = tk.StringVar(value=str(self._config.get("memory_mb", "2048")))
        preset_id = normalize_launch_preset(
            self._config.get("launch_preset", DEFAULT_LAUNCH_PRESET)
        )
        self.launch_preset_label_var = tk.StringVar(value=PRESET_LABELS[preset_id])
        raw_auto_mem = self._config.get("auto_memory")
        self.auto_memory_var = tk.BooleanVar(
            value=raw_auto_mem if isinstance(raw_auto_mem, bool) else True
        )
        self.memory_optimize_on_launch_var = tk.BooleanVar(
            value=memory_optimize_on_launch_enabled(self._config)
        )
        self.global_jvm_args_var = tk.StringVar(
            value=str(self._config.get("global_jvm_args", "") or "")
        )
        req_mode = normalize_dep_required_mode(
            self._config.get("dep_required_mode", "auto")
        )
        opt_mode = normalize_dep_optional_mode(
            self._config.get("dep_optional_mode", "skip")
        )
        self.dep_required_label_var = tk.StringVar(value=REQUIRED_MODE_LABELS[req_mode])
        self.dep_optional_label_var = tk.StringVar(value=OPTIONAL_MODE_LABELS[opt_mode])
        raw_auto_best = self._config.get("auto_select_best_version")
        self.auto_select_best_version_var = tk.BooleanVar(
            value=raw_auto_best if isinstance(raw_auto_best, bool) else True
        )
        self.dep_max_depth_var = tk.StringVar(
            value=str(clamp_dep_max_depth(self._config.get("dep_max_depth", 3)))
        )
        raw_isolated = self._config.get("isolated")
        self.isolation_var = tk.BooleanVar(
            value=raw_isolated if isinstance(raw_isolated, bool) else True
        )
        self.status_var = tk.StringVar(value="等待选择游戏目录")
        self.version_hint_var = tk.StringVar(
            value="选择游戏目录后自动扫描 versions 文件夹"
        )
        self.profile_badge_var = tk.StringVar(value="")
        self.java_hint_var = tk.StringVar(value="尚未检测 Java")
        self.game_dir_hint_var = tk.StringVar(value="实际游戏目录：—")
        self.launch_env_summary_var = tk.StringVar(value="")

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
        self.dl_version_hint_var = tk.StringVar(value="")
        self.dl_loader_hint_var = tk.StringVar(value="")
        self.threads_var = tk.StringVar(value=str(self._config.get("threads", 8)))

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
        self.settings_page = SettingsPage(self.page_container, self)
        self._pages = {
            "launch": self.launch_page,
            "download": self.download_page,
            "content": self.content_page,
            "queue": self.queue_page,
            "settings": self.settings_page,
        }
        for page in self._pages.values():
            page.grid(row=0, column=0, sticky="nsew")

        self._build_log_drawer(self.workspace)
        self._apply_account_state()
        self.sync_memory_ui()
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
            f"v{APP_VERSION}",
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

        self.update_button = make_button(
            bottom,
            f"检查更新 · v{APP_VERSION}",
            self._open_update_dialog,
            font_family=self._font_family,
            height=28,
            font_size=11,
        )
        self.update_button.pack(fill="x")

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
        elif name == "settings":
            self.settings_page.on_tab_shown()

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
        for page in (
            self.download_page,
            self.content_page,
            self.queue_page,
            self.settings_page,
        ):
            if hasattr(page, "refresh_theme"):
                page.refresh_theme()
        for dialog in (
            self._version_dialog,
            self._cache_dialog,
            self._java_dialog,
            self._crash_dialog,
            self._update_dialog,
            getattr(self.content_page, "_dep_dialog", None),
        ):
            if dialog is not None:
                try:
                    if dialog.winfo_exists() and hasattr(dialog, "refresh_theme"):
                        dialog.refresh_theme()
                except tk.TclError:
                    pass

    # ------------------------------------------------------------------
    # Global launch & download settings helpers
    # ------------------------------------------------------------------

    def current_launch_preset_id(self) -> str:
        return LABEL_TO_PRESET.get(
            self.launch_preset_label_var.get(), DEFAULT_LAUNCH_PRESET
        )

    def current_dep_required_mode(self) -> str:
        return LABEL_TO_REQUIRED_MODE.get(self.dep_required_label_var.get(), "auto")

    def current_dep_optional_mode(self) -> str:
        return LABEL_TO_OPTIONAL_MODE.get(self.dep_optional_label_var.get(), "skip")

    def current_dep_max_depth(self) -> int:
        return clamp_dep_max_depth(self.dep_max_depth_var.get())

    @property
    def _java_manual(self) -> bool:
        if hasattr(self, "auto_java_var"):
            return not bool(self.auto_java_var.get())
        return not auto_java_enabled(self._config)

    @_java_manual.setter
    def _java_manual(self, value: bool) -> None:
        if hasattr(self, "auto_java_var"):
            self.auto_java_var.set(not bool(value))
        if hasattr(self, "settings_page"):
            self.settings_page.sync_controls()

    def global_launch_settings(self) -> GlobalLaunchSettings:
        return GlobalLaunchSettings(
            preset=self.current_launch_preset_id(),
            auto_memory=bool(self.auto_memory_var.get()),
            global_jvm_args=self.global_jvm_args_var.get().strip(),
            memory_optimize_on_launch=bool(self.memory_optimize_on_launch_var.get()),
        )

    def dependency_policy(self) -> DependencyPolicy:
        return DependencyPolicy(
            required_mode=self.current_dep_required_mode(),
            optional_mode=self.current_dep_optional_mode(),
            max_depth=self.current_dep_max_depth(),
        ).validated()

    def refresh_system_memory(self, *, redetect: bool = True) -> SystemMemoryInfo | None:
        if redetect or self._system_memory is None:
            self._system_memory = detect_system_memory()
        return self._system_memory

    def recommended_memory_for_current_version(self) -> int:
        return recommend_memory_mb(
            self._system_memory,
            is_modded=is_modded_loader(self._current_version_loader),
            preset=self.current_launch_preset_id(),
        )

    def sync_memory_ui(self) -> None:
        rec = self.recommended_memory_for_current_version()
        auto_mem = bool(self.auto_memory_var.get())

        if self._system_memory is not None:
            mem_summary = (
                f"本机内存：{self._system_memory.summary_text()} · 建议分配：{rec} MB"
            )
        else:
            mem_summary = f"本机内存：未能自动探测 · 建议分配：{rec} MB"

        warning: str | None = None
        if not auto_mem:
            try:
                manual_val = int(str(self.memory_var.get()).strip())
            except (TypeError, ValueError):
                manual_val = 2048
            warning = memory_warning_text(manual_val, self._system_memory)

        if hasattr(self, "settings_page"):
            self.settings_page.sync_controls()
            self.settings_page.update_memory_display(mem_summary, warning)

        self.update_launch_env_summary()

    def update_launch_env_summary(self) -> None:
        """Render the concise 1-line read-only runtime summary on the Launch page."""
        if not hasattr(self, "launch_page"):
            return

        active_profile = (
            self._version_profile if self._version_profile.enabled else VersionProfile()
        )
        java_label, java_level = self._java_summary_status()

        if active_profile.memory_mb is not None:
            mem_label = f"独立内存 {active_profile.memory_mb} MB"
        elif bool(self.auto_memory_var.get()):
            mem_label = f"自动内存 {self.recommended_memory_for_current_version()} MB"
        else:
            try:
                manual_val = int(str(self.memory_var.get()).strip())
            except (TypeError, ValueError):
                manual_val = 2048
            mem_label = f"手动内存 {manual_val} MB"

        if active_profile.custom_jvm_args:
            gc_label = "单版本 JVM"
        else:
            gc_label = PRESET_LABELS[self.current_launch_preset_id()]

        iso_label = "版本隔离" if bool(self.isolation_var.get()) else "游戏根目录"
        summary = f"{java_label} · {mem_label} · {gc_label} · {iso_label}"

        if java_level == "error":
            color = RED
            show_actions = True
        elif java_level == "warn":
            color = YELLOW
            show_actions = True
        else:
            color = MUTED
            show_actions = False

        self.launch_page.update_env_summary(
            summary,
            color=color,
            show_java_actions=show_actions,
        )

    def optimize_memory_async(self) -> None:
        """Run safe Windows working-set optimization in a background thread."""
        if self._closing or self._memory_optimizing:
            return
        self._memory_optimizing = True
        if hasattr(self, "settings_page"):
            self.settings_page.set_memory_opt_status("正在整理系统空闲内存…", optimizing=True)

        def worker() -> None:
            result = optimize_system_memory()
            self._post("memory_optimized", result)

        threading.Thread(target=worker, daemon=True, name="memory-optimize").start()

    def _event_memory_optimized(self, result: MemoryOptimizationResult) -> None:
        self._memory_optimizing = False
        if self._closing:
            return
        if result.after is not None:
            self._system_memory = result.after
        self.sync_memory_ui()
        summary = result.summary_text()
        if hasattr(self, "settings_page"):
            self.settings_page.set_memory_opt_status(summary, optimizing=False)
        self._append_log(summary, "success" if result.reclaimed_mb > 0 else "muted")

    def _event_launch_memory_optimized(self, result: MemoryOptimizationResult) -> None:
        if self._closing:
            return
        if result.after is not None:
            self._system_memory = result.after
        self.sync_memory_ui()
        if hasattr(self, "settings_page"):
            self.settings_page.set_memory_opt_status(
                result.summary_text(), optimizing=False
            )

    def _on_manual_memory_change(self) -> None:
        self.sync_memory_ui()
        self._save_config()

    def _on_settings_changed(self) -> None:
        self.sync_memory_ui()
        if hasattr(self, "content_page") and self.content_page._selected_version is not None:
            self.content_page._update_deps_label(self.content_page._selected_version)
        self._save_config()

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
        self.sync_memory_ui()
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

    def _schedule_startup_update_check(self) -> None:
        self._update_after_id = None
        if self._closing or not auto_check_updates_enabled():
            return
        self._start_update_check(manual=False)

    def _start_update_check(self, *, manual: bool = False) -> None:
        if self._closing or self._update_checking:
            return
        self._update_checking = True
        ignore_ver = ignored_update_version()

        def worker() -> None:
            result = check_for_updates(
                APP_VERSION,
                force=manual,
                ignore_version=ignore_ver,
            )
            self._post("update_checked", result, manual)

        threading.Thread(target=worker, daemon=True, name="update-check").start()

    def _refresh_update_button(self) -> None:
        if not hasattr(self, "update_button"):
            return
        result = self._latest_update_result
        if result is not None and result.has_update and result.latest is not None:
            self.update_button.configure(
                text=f"发现新版本 v{result.latest.version}",
                fg_color=ACCENT_SOFT,
                hover_color=SELECT_BG,
                text_color=ACCENT,
                border_color=ACCENT,
            )
        else:
            self.update_button.configure(
                text=f"检查更新 · v{APP_VERSION}",
                fg_color=CARD,
                hover_color=CARD_HOVER,
                text_color=TEXT,
                border_color=BORDER,
            )

    def _on_update_result_updated(self, result: UpdateCheckResult) -> None:
        self._latest_update_result = result
        self._refresh_update_button()

    def _event_update_checked(
        self, result: UpdateCheckResult, manual: bool = False
    ) -> None:
        self._update_checking = False
        self._latest_update_result = result
        self._refresh_update_button()
        if self._update_dialog is not None:
            try:
                if self._update_dialog.winfo_exists():
                    self._update_dialog.apply_result(result)
            except tk.TclError:
                pass
        if result.error:
            self._append_log(f"更新检查：{result.error}", "muted")
        elif result.has_update and result.latest is not None:
            self._append_log(
                f"发现新版本 v{result.latest.version}（只读提醒，可在侧边栏“检查更新”查看详情）。",
                "info",
            )
        elif manual and result.latest is not None:
            self._append_log(f"当前已是最新版本 v{APP_VERSION}。", "muted")

    def _open_update_dialog(self) -> None:
        if self._closing:
            return
        if self._update_dialog is not None:
            try:
                if self._update_dialog.winfo_exists():
                    self._update_dialog.deiconify()
                    self._update_dialog.lift()
                    self._update_dialog.focus_set()
                    return
            except tk.TclError:
                pass
        self._update_dialog = UpdateDialog(self, result=self._latest_update_result)
        if self._latest_update_result is None:
            self._update_dialog.set_checking(True)
            self._start_update_check(manual=True)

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
        if hasattr(self, "launch_page"):
            self.launch_page.set_busy(busy)
        if hasattr(self, "settings_page"):
            self.settings_page.set_busy(busy)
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
                "完整性检查正在进行",
                "文件完整性检查仍在进行，确定退出吗？",
                parent=self,
            ):
                return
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
        if getattr(self, "_update_after_id", None) is not None:
            try:
                self.after_cancel(self._update_after_id)
            except tk.TclError:
                pass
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
