"""Mojang Java runtime manager dialog."""

from __future__ import annotations

import os
import subprocess
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ...core.errors import LauncherError
from ...core.java import probe_java
from ...core.java_runtime import (
    JavaRuntimeCatalog,
    JavaRuntimeComponent,
    JavaRuntimeOutcome,
    RuntimeProgress,
    build_install_plan,
    default_install_root,
    default_platform,
    fetch_catalog,
    fetch_component_manifest,
    find_installed_runtime,
    format_runtime_report,
    install_java_runtime,
    resolve_component,
    scan_installed_runtimes,
    validate_install_root,
    verify_java_runtime,
)
from ...core.mirrors import DEFAULT_SOURCE_ID, get_source, source_by_label, source_labels
from ...core.net import (
    CancelledError,
    HttpClient,
    PauseToken,
    format_eta,
    format_speed,
    human_size,
)
from ..theme import (
    ACCENT,
    BG,
    BLUE,
    BORDER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    RED,
    TEXT,
    YELLOW,
    bring_toplevel_front,
    center_toplevel,
    configure_textbox_tags,
    make_button,
    make_card,
    make_checkbox,
    make_combo,
    make_entry,
    make_label,
    make_progressbar,
    make_treeview,
    resolve_color,
)


class JavaRuntimeDialog(ctk.CTkToplevel):
    """Browse, consent to, install and repair Mojang Java runtimes."""

    def __init__(self, owner) -> None:
        super().__init__(owner)
        self.owner = owner
        self._font = owner._font_family
        self._catalog: JavaRuntimeCatalog | None = None
        self._components: list[JavaRuntimeComponent] = []
        self._by_id: dict[str, JavaRuntimeComponent] = {}
        self._installed = {}
        self._manifests = {}
        self._selected: JavaRuntimeComponent | None = None
        self._manifest = None
        self._busy = False
        self._cancel: threading.Event | None = None
        self._pause: PauseToken | None = None
        self._catalog_generation = 0
        self._manifest_generation = 0
        self._install_generation = 0
        self._preferred_component = str(owner._config.get("java_component", ""))
        self._setup_variables()
        self.title("Java 运行时管理")
        self.configure(fg_color=BG)
        self.minsize(960, 700)
        self.transient(owner)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        screen_height = self.winfo_screenheight()
        center_toplevel(self, owner, 1040, min(920, max(740, screen_height - 90)))
        self._refresh_info()
        self._on_root_changed()
        self.after(20, lambda: bring_toplevel_front(self))
        self.after(80, self._load_catalog)

    def _setup_variables(self) -> None:
        owner = self.owner
        configured_source = owner.dl_source_var.get()
        labels = [label for _sid, label in source_labels()]
        if configured_source not in labels:
            configured_source = get_source(DEFAULT_SOURCE_ID).name
        configured_root = str(owner._config.get("java_runtime_dir", "")).strip()
        if not configured_root:
            configured_root = str(
                default_install_root(
                    owner.root_info.root if owner.root_info is not None else None
                )
            )
        self.source_var = tk.StringVar(value=configured_source)
        self.path_var = tk.StringVar(value=configured_root)
        self.required_var = tk.StringVar(value="—")
        self.detected_var = tk.StringVar(value="—")
        self.current_var = tk.StringVar(value="—")
        self.detail_var = tk.StringVar(value="请选择下方组件。")
        self.size_var = tk.StringVar(value="选择组件后显示文件数与下载量")
        self.path_hint_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="准备获取 Mojang Java 运行时清单…")
        self.progress_var = tk.StringVar(value="只有勾选确认并点击下载后才会联网。")
        self.consent_var = tk.BooleanVar(value=False)
        self.use_after_var = tk.BooleanVar(value=True)

    def _build(self) -> None:
        outer = ctk.CTkFrame(self, fg_color="transparent")
        outer.pack(fill="both", expand=True, padx=18, pady=12)
        outer.grid_columnconfigure(0, weight=1)
        outer.grid_rowconfigure(3, weight=1)

        header = ctk.CTkFrame(outer, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        header.grid_columnconfigure(1, weight=1)
        make_label(
            header,
            "Java 运行时管理",
            font_family=self._font,
            size=16,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        self.status_label = make_label(
            header,
            textvariable=self.status_var,
            font_family=self._font,
            size=12,
            text_color=BLUE,
        )
        self.status_label.grid(row=0, column=1, sticky="w", padx=(14, 0))

        info = make_card(outer)
        info.grid(row=1, column=0, sticky="ew")
        body = ctk.CTkFrame(info, fg_color="transparent")
        body.pack(fill="x", padx=14, pady=10)
        body.grid_columnconfigure(1, weight=1)
        for row, (label, variable) in enumerate(
            (
                ("当前版本", self.required_var),
                ("已检测 Java", self.detected_var),
                ("当前使用", self.current_var),
            )
        ):
            make_label(
                body, label, font_family=self._font, size=12, text_color=MUTED
            ).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=1)
            make_label(
                body,
                textvariable=variable,
                font_family=self._font,
                size=12,
                text_color=TEXT,
                justify="left",
                anchor="w",
                wraplength=860,
            ).grid(row=row, column=1, sticky="w", pady=1)

        table_header = ctk.CTkFrame(outer, fg_color="transparent")
        table_header.grid(row=2, column=0, sticky="ew", pady=(10, 4))
        make_label(
            table_header,
            "Mojang 官方运行时组件",
            font_family=self._font,
            size=13,
            weight="bold",
            text_color=TEXT,
        ).pack(side="left")
        make_label(
            table_header,
            "选择一个组件才会获取其文件清单；不会自动下载",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).pack(side="left", padx=(10, 0))

        headings = {
            "component": ("组件", 240, "w"),
            "java": ("Java", 80, "center"),
            "version": ("版本", 170, "center"),
            "platform": ("平台", 150, "center"),
            "status": ("本机状态", 190, "center"),
        }
        table_box, self.tree, _scroll = make_treeview(
            outer,
            ("component", "java", "version", "platform", "status"),
            headings,
            height=5,
            stretch_columns=("component", "status"),
        )
        table_box.grid(row=3, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._on_tree_select())

        make_label(
            outer,
            textvariable=self.detail_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            justify="left",
            anchor="w",
            wraplength=960,
        ).grid(row=4, column=0, sticky="w", pady=(6, 0))

        options = make_card(outer)
        options.grid(row=5, column=0, sticky="ew", pady=(8, 0))
        options_body = ctk.CTkFrame(options, fg_color="transparent")
        options_body.pack(fill="x", padx=14, pady=10)
        options_body.grid_columnconfigure(1, weight=1)

        make_label(
            options_body, "安装位置", font_family=self._font, size=12, text_color=TEXT
        ).grid(row=0, column=0, sticky="w", padx=(0, 12), pady=3)
        self.path_entry = make_entry(
            options_body, self.path_var, font_family=self._font, font_size=12
        )
        self.path_entry.grid(row=0, column=1, sticky="ew", pady=3)
        self.path_entry.bind("<Return>", lambda _event: self._on_root_changed())
        self.path_entry.bind("<FocusOut>", lambda _event: self._on_root_changed())
        path_buttons = ctk.CTkFrame(options_body, fg_color="transparent")
        path_buttons.grid(row=0, column=2, sticky="e", padx=(8, 0), pady=3)
        self.browse_button = make_button(
            path_buttons, "浏览…", self._browse_root, font_family=self._font, width=80
        )
        self.browse_button.pack(side="left")
        self.default_button = make_button(
            path_buttons, "默认位置", self._use_default_root, font_family=self._font, width=88
        )
        self.default_button.pack(side="left", padx=(6, 0))

        make_label(
            options_body,
            textvariable=self.path_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            justify="left",
            anchor="w",
            wraplength=860,
        ).grid(row=1, column=1, columnspan=2, sticky="w", pady=(0, 4))

        make_label(
            options_body, "下载源", font_family=self._font, size=12, text_color=TEXT
        ).grid(row=2, column=0, sticky="w", padx=(0, 12), pady=3)
        self.source_combo = make_combo(
            options_body,
            self.source_var,
            [label for _sid, label in source_labels()],
            command=lambda _v: self._on_source_change(),
            font_family=self._font,
        )
        self.source_combo.grid(row=2, column=1, sticky="ew", pady=3)
        make_label(
            options_body,
            "文件仍按 Mojang 清单的 SHA-1 校验",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=2, column=2, sticky="w", padx=(8, 0))

        helper = ctk.CTkFrame(options_body, fg_color="transparent")
        helper.grid(row=3, column=1, columnspan=2, sticky="w", pady=(6, 0))
        self.links_button = make_button(
            helper, "官网下载 Java", self._show_links, font_family=self._font, width=120
        )
        self.links_button.pack(side="left")
        self.import_button = make_button(
            helper, "导入已有 Java…", self._import_java, font_family=self._font, width=124
        )
        self.import_button.pack(side="left", padx=(8, 0))
        self.open_button = make_button(
            helper, "打开安装目录", self._open_install_dir, font_family=self._font, width=112
        )
        self.open_button.pack(side="left", padx=(8, 0))

        consent_card = make_card(outer)
        consent_card.grid(row=6, column=0, sticky="ew", pady=(8, 0))
        consent_body = ctk.CTkFrame(consent_card, fg_color="transparent")
        consent_body.pack(fill="x", padx=14, pady=10)
        consent_body.grid_columnconfigure(0, weight=1)
        self.consent_check = make_checkbox(
            consent_body,
            "请选择组件并等待组件信息加载完成",
            self.consent_var,
            command=self._on_consent_toggle,
            font_family=self._font,
            font_size=12,
        )
        self.consent_check.configure(state="disabled")
        self.consent_check.grid(row=0, column=0, columnspan=2, sticky="w")

        make_label(
            consent_body,
            textvariable=self.size_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            justify="left",
            anchor="w",
            wraplength=760,
        ).grid(row=1, column=0, sticky="w", pady=(6, 0))
        action_row = ctk.CTkFrame(consent_body, fg_color="transparent")
        action_row.grid(row=1, column=1, sticky="e", pady=(6, 0))
        self.verify_button = make_button(
            action_row, "校验选中安装", self._verify_selected, font_family=self._font, width=112
        )
        self.verify_button.pack(side="left")
        self.download_button = make_button(
            action_row,
            "开始下载并安装",
            self._start_download,
            primary=True,
            font_family=self._font,
            width=136,
        )
        self.download_button.pack(side="left", padx=(8, 0))

        self.use_after_check = make_checkbox(
            consent_body,
            "下载/校验完成后切换为该 Java",
            self.use_after_var,
            font_family=self._font,
            font_size=11,
            text_color=MUTED,
        )
        self.use_after_check.grid(row=2, column=0, sticky="w", pady=(4, 0))

        progress_row = ctk.CTkFrame(outer, fg_color="transparent")
        progress_row.grid(row=7, column=0, sticky="ew", pady=(8, 0))
        progress_row.grid_columnconfigure(0, weight=1)
        self.progress = make_progressbar(progress_row, height=8)
        self.progress.grid(row=0, column=0, sticky="ew")
        self.pause_button = make_button(
            progress_row, "暂停", self._toggle_pause, font_family=self._font, width=74
        )
        self.pause_button.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.pause_button.configure(state="disabled")
        self.cancel_button = make_button(
            progress_row, "取消", self._cancel_download, font_family=self._font, width=74
        )
        self.cancel_button.grid(row=0, column=2, sticky="e", padx=(8, 0))
        self.cancel_button.configure(state="disabled")
        make_label(
            progress_row,
            textvariable=self.progress_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(3, 0))

        log_card = make_card(outer)
        log_card.grid(row=8, column=0, sticky="ew", pady=(8, 0))
        log_header = ctk.CTkFrame(log_card, fg_color="transparent")
        log_header.pack(fill="x", padx=12, pady=(8, 4))
        make_label(
            log_header,
            "操作日志",
            font_family=self._font,
            size=12,
            weight="bold",
            text_color=TEXT,
        ).pack(side="left")
        make_label(
            log_header,
            "只有勾选确认并点击下载后才会写入文件；可随时取消，未完成分片会保留以便续传。",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).pack(side="left", padx=(10, 0))
        self.log_text = ctk.CTkTextbox(
            log_card,
            height=68,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT,
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
            state="disabled",
        )
        self.log_text.pack(fill="x", padx=12, pady=(0, 10))
        self.refresh_theme()

    def refresh_theme(self) -> None:
        self.tree.tag_configure("installed", foreground=resolve_color(ACCENT))
        configure_textbox_tags(self.log_text)

    # -- basic helpers ---------------------------------------------

    def _append_log(self, message: str, tag: str = "muted") -> None:
        if not hasattr(self, "log_text"):
            return
        timestamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{timestamp}] {message}\n", tag)
        inner = getattr(self.log_text, "_textbox", self.log_text)
        lines = int(inner.index("end-1c").split(".")[0])
        if lines > 500:
            self.log_text.delete("1.0", "100.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_status(self, text: str, color: str | tuple[str, str] = BLUE) -> None:
        self.status_var.set(text)
        self.status_label.configure(text_color=color)

    def _refresh_info(self) -> None:
        owner = self.owner
        summary = owner.selected_version
        if summary is None:
            self.required_var.set("未选择游戏版本（仍可安装 Java 供以后使用）")
        else:
            required = owner.required_java_major
            self.required_var.set(
                f"{summary.version_id} · "
                + (f"需要 Java {required}" if required else "该版本未声明 Java 要求")
            )
        runtimes = list(owner.java_runtimes)
        current = owner.java_var.get().strip()
        current_runtime = owner._java_runtime
        if (
            current_runtime is not None
            and self._same_path(current_runtime.path, current)
            and all(not self._same_path(item.path, current) for item in runtimes)
        ):
            runtimes.insert(0, current_runtime)
        if not runtimes:
            self.detected_var.set("未检测到 Java（可下载、手动指定或查看官方网址）")
        else:
            self.detected_var.set(
                "；".join(
                    f"Java {item.major}（{item.path}）" for item in runtimes[:6]
                )
                + (f" 等 {len(runtimes)} 个" if len(runtimes) > 6 else "")
            )
        self.current_var.set(current or "未选择")

    @staticmethod
    def _same_path(left, right) -> bool:
        if not left or not right:
            return False
        try:
            return Path(left).resolve() == Path(right).resolve()
        except OSError:
            return os.path.normcase(str(left)) == os.path.normcase(str(right))

    def _source_id(self) -> str:
        return source_by_label(self.source_var.get()).id

    def _effective_root(self):
        try:
            return validate_install_root(self.path_var.get()), None
        except LauncherError as exc:
            return None, str(exc)

    def _default_root_text(self) -> str:
        return str(
            default_install_root(
                self.owner.root_info.root
                if self.owner.root_info is not None
                else None
            )
        )

    def _scan_roots(self) -> list[Path]:
        roots: list[Path] = []
        for value in (
            self.path_var.get(),
            self.owner._config.get("java_runtime_dir", ""),
            self._default_root_text(),
        ):
            text = str(value or "").strip()
            if not text:
                continue
            try:
                roots.append(validate_install_root(text))
            except LauncherError:
                continue
        unique: list[Path] = []
        for item in roots:
            if item not in unique:
                unique.append(item)
        return unique

    # -- catalog / component list ----------------------------------

    def _load_catalog(self) -> None:
        if self._busy:
            return
        self._catalog_generation += 1
        generation = self._catalog_generation
        self._set_status("正在获取 Mojang Java 运行时清单…", BLUE)
        self._set_busy(True)
        source_id = self._source_id()
        scan_roots = self._scan_roots()

        def worker() -> None:
            try:
                source = get_source(source_id)
                catalog = fetch_catalog(
                    source,
                    logger=lambda message: self.owner._post(
                        "java_dialog_event", "log", message, "muted"
                    ),
                )
                installed = {
                    item.component_id: item
                    for item in scan_installed_runtimes(scan_roots)
                }
                self.owner._post(
                    "java_dialog_event", "catalog_loaded", generation, catalog, installed
                )
            except Exception as exc:  # noqa: BLE001
                self.owner._post(
                    "java_dialog_event", "catalog_failed", generation, str(exc)
                )

        threading.Thread(target=worker, daemon=True, name="java-catalog").start()

    def _on_catalog_loaded(self, generation: int, catalog, installed) -> None:
        if generation != self._catalog_generation:
            return
        self._set_busy(False)
        self._catalog = catalog
        self._installed = installed
        self._components = catalog.components(default_platform())
        self._by_id = {item.id: item for item in self._components}
        self.tree.delete(*self.tree.get_children())
        for component in self._components:
            found = installed.get(component.id)
            if found is not None:
                status = f"已安装 {found.version or ''}".strip()
                tags = ("installed",)
            else:
                status = "未安装"
                tags = ()
            self.tree.insert(
                "",
                "end",
                iid=component.id,
                values=(
                    component.id,
                    f"Java {component.java_major}" if component.java_major else "Java ?",
                    component.version,
                    component.platform,
                    status,
                ),
                tags=tags,
            )
        if not self._components:
            self._set_status("没有可用的 Windows 组件", RED)
            self.detail_var.set("Mojang 清单没有 windows 平台组件，请查看手动下载网址。")
            self._update_consent(reset=True)
            return
        required = self.owner.required_java_major
        selector = self._preferred_component if required is None else None
        try:
            chosen = resolve_component(catalog, selector, required_major=required)
        except LauncherError as exc:
            chosen = self._components[0]
            self._append_log(str(exc), "warning")
        self._preferred_component = ""
        self.tree.selection_set(chosen.id)
        self.tree.see(chosen.id)
        self._select_component(chosen)
        cache_note = "（本地缓存）" if catalog.from_cache else "（在线）"
        self._set_status(f"已获取 {len(self._components)} 个组件{cache_note}", MUTED)
        self._append_log(
            f"Java 清单：{len(self._components)} 个组件{cache_note}；"
            "选择组件后才会获取文件清单，点击下载前不会写入任何文件。",
            "muted",
        )

    def _on_catalog_failed(self, generation: int, message: str) -> None:
        if generation != self._catalog_generation:
            return
        self._set_busy(False)
        self._set_status("获取 Java 清单失败", RED)
        self.detail_var.set(f"无法获取组件清单：{message}")
        self._append_log(message, "error")
        self._update_consent(reset=True)
        messagebox.showwarning(
            "无法获取 Java 组件清单",
            f"{message}\n\n"
            "你可以点击“手动下载网址…”查看 Mojang 清单和 Adoptium / Microsoft "
            "等发行版，或检查网络后在下方切换下载源重试。",
            parent=self,
        )

    def _on_tree_select(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        component = self._by_id.get(selection[0])
        if component is None or component is self._selected:
            return
        self._select_component(component)

    def _select_component(self, component: JavaRuntimeComponent) -> None:
        self._selected = component
        self._manifest = None
        self.consent_var.set(False)
        self.size_var.set("正在获取组件文件清单…")
        self._set_status(f"正在读取 {component.id} 的文件清单…", BLUE)
        self._update_consent(reset=True)
        self._load_manifest(component)

    def _load_manifest(self, component: JavaRuntimeComponent) -> None:
        self._manifest_generation += 1
        generation = self._manifest_generation
        source_id = self._source_id()
        key = f"{component.id}|{component.manifest_sha1}|{source_id}"
        cached = self._manifests.get(key)
        if cached is not None:
            self._apply_manifest(component, cached, from_cache=True)
            return

        def worker() -> None:
            try:
                manifest = fetch_component_manifest(
                    component,
                    get_source(source_id),
                    logger=lambda message: self.owner._post(
                        "java_dialog_event", "log", message, "muted"
                    ),
                )
                self.owner._post(
                    "java_dialog_event",
                    "manifest_loaded",
                    generation,
                    component.id,
                    key,
                    manifest,
                )
            except Exception as exc:  # noqa: BLE001
                self.owner._post(
                    "java_dialog_event",
                    "manifest_failed",
                    generation,
                    component.id,
                    str(exc),
                )

        threading.Thread(target=worker, daemon=True, name="java-manifest").start()

    def _on_manifest_loaded(self, generation: int, component_id: str, key: str, manifest) -> None:
        if generation != self._manifest_generation:
            return
        if self._selected is None or self._selected.id != component_id:
            return
        self._manifests[key] = manifest
        self._apply_manifest(self._selected, manifest, from_cache=False)

    def _on_manifest_failed(self, generation: int, component_id: str, message: str) -> None:
        if generation != self._manifest_generation:
            return
        if self._selected is None or self._selected.id != component_id:
            return
        self._manifest = None
        self.size_var.set("无法获取该组件的文件清单")
        self._set_status("组件清单获取失败", RED)
        self._append_log(message, "error")
        self._update_consent(reset=True)

    def _apply_manifest(self, component, manifest, *, from_cache: bool) -> None:
        self._manifest = manifest
        root, _error = self._effective_root()
        target = str(root / component.id) if root is not None else "（安装位置无效）"
        self.size_var.set(
            f"{manifest.file_count} 个文件 / {human_size(manifest.total_bytes)}"
            "（按 Mojang 清单 SHA-1 逐个校验）"
        )
        self.detail_var.set(
            f"{component.id} · Java {component.java_major} {component.version}："
            f"{manifest.file_count} 个文件，下载约 {human_size(manifest.total_bytes)}；"
            f"目标 {target}"
            + ("；组件清单来自本地缓存" if from_cache else "")
        )
        self._set_status(
            f"已获取 {component.id} 文件清单"
            + ("（缓存）" if from_cache else "（在线）"),
            MUTED,
        )
        self._refresh_installed_status(component)
        self._update_consent(reset=False)

    # -- path / source / consent -----------------------------------

    def _browse_root(self) -> None:
        initial = self.path_var.get().strip() or self._default_root_text()
        selected = filedialog.askdirectory(
            title="选择 Java 安装位置",
            initialdir=initial if Path(initial).is_dir() else None,
            mustexist=False,
            parent=self,
        )
        if selected:
            self.path_var.set(selected)
            self._on_root_changed()

    def _use_default_root(self) -> None:
        self.path_var.set(self._default_root_text())
        self._on_root_changed()

    def _on_root_changed(self) -> None:
        if self._busy:
            return
        root, error = self._effective_root()
        if error:
            self.path_hint_var.set(f"安装位置不可用：{error}")
            self.path_entry.configure(border_color=RED)
        else:
            self.path_entry.configure(border_color=BORDER)
            if self._selected is not None:
                self.path_hint_var.set(
                    f"将安装到：{root / self._selected.id}（下载前仍可修改）"
                )
            else:
                self.path_hint_var.set(f"Java 将安装到：{root}")
        if self._components:
            for component in self._components:
                self._refresh_installed_status(component)
        elif self._selected is not None:
            self._refresh_installed_status(self._selected)
        self._update_consent(reset=True)

    def _refresh_installed_status(self, component: JavaRuntimeComponent) -> None:
        root, _error = self._effective_root()
        found = (
            find_installed_runtime(root, component.id)
            if root is not None
            else None
        )
        if found is None:
            self._installed.pop(component.id, None)
        else:
            self._installed[component.id] = found
        if self.tree.exists(component.id):
            status = (
                f"已安装 {found.version or ''}".strip() if found is not None else "未安装"
            )
            self.tree.set(component.id, "status", status)
            self.tree.item(
                component.id, tags=("installed",) if found is not None else ()
            )

    def _on_source_change(self) -> None:
        if self._busy:
            return
        if self._selected is not None:
            self._preferred_component = self._selected.id
        self._catalog = None
        self._components = []
        self._by_id = {}
        self._selected = None
        self._manifest = None
        self.tree.delete(*self.tree.get_children())
        self.consent_var.set(False)
        self._append_log(f"已切换下载源：{self.source_var.get()}", "muted")
        self._load_catalog()

    def _on_consent_toggle(self) -> None:
        self.download_button.configure(
            state=(
                "normal"
                if self.consent_var.get()
                and self._manifest is not None
                and self._selected is not None
                and not self._busy
                else "disabled"
            )
        )

    def _update_consent(self, *, reset: bool) -> None:
        if reset:
            self.consent_var.set(False)
        if self._busy:
            self.consent_check.configure(state="disabled")
            self.download_button.configure(state="disabled")
            return
        if self._selected is None or self._manifest is None:
            self.consent_check.configure(
                state="disabled",
                text="请选择组件，并等待组件文件清单加载完成",
            )
            self.download_button.configure(state="disabled")
            self.verify_button.configure(state="disabled")
            return
        root, error = self._effective_root()
        if error or root is None:
            self.consent_check.configure(
                state="disabled", text=f"安装位置不可用：{error}"
            )
            self.download_button.configure(state="disabled")
            self.verify_button.configure(state="disabled")
            return
        component = self._selected
        installed = find_installed_runtime(root, component.id)
        if installed is not None:
            self._installed[component.id] = installed
        action = "校验并补齐" if installed is not None else "下载并安装"
        target = root / component.id
        self.consent_check.configure(
            state="normal",
            text=(
                f"我确认{action} Java {component.java_major or '?'} "
                f"{component.version}（{component.id}，"
                f"{self._manifest.file_count} 个文件，约 "
                f"{human_size(self._manifest.total_bytes)}）到：{target}"
            ),
        )
        self.download_button.configure(
            text="校验并补齐" if installed is not None else "开始下载并安装",
            state="normal" if self.consent_var.get() else "disabled",
        )
        self.verify_button.configure(
            state="normal" if installed is not None else "disabled"
        )
        if self.path_hint_var.get() != f"将安装到：{target}（下载前仍可修改）":
            self.path_hint_var.set(f"将安装到：{target}（下载前仍可修改）")

    # -- download ---------------------------------------------------

    def _start_download(self) -> None:
        if self._busy or self._selected is None or self._manifest is None:
            return
        if not self.consent_var.get():
            messagebox.showinfo(
                "需要确认",
                "请先勾选确认框，明确允许下载并写入所选目录。",
                parent=self,
            )
            return
        root, error = self._effective_root()
        if error or root is None:
            messagebox.showerror("安装位置无效", error or "请选择安装位置", parent=self)
            return
        component = self._selected
        manifest = self._manifest
        source = get_source(self._source_id())
        target = root / component.id
        installed = find_installed_runtime(root, component.id)
        action = "校验并补齐" if installed is not None else "下载并安装"
        proceed = messagebox.askyesno(
            f"确认{action} Java",
            f"组件：{component.id}（Java {component.java_major} {component.version}）\n"
            f"文件：{manifest.file_count} 个，约 {human_size(manifest.total_bytes)}\n"
            f"来源：{source.name}\n"
            f"目标：{target}\n\n"
            "只会替换校验不通过或缺失的文件；已有完整文件会跳过。\n"
            "现在开始下载？",
            parent=self,
        )
        if not proceed:
            self._append_log("用户取消下载确认。", "muted")
            return
        try:
            plan = build_install_plan(component, manifest, root, source)
        except LauncherError as exc:
            messagebox.showerror("无法准备安装", str(exc), parent=self)
            return

        self._install_generation += 1
        generation = self._install_generation
        self._cancel = threading.Event()
        self._pause = PauseToken()
        self._busy = True
        self._set_busy(True)
        self.pause_button.configure(state="normal", text="暂停")
        self.progress.set(0)
        self.progress_var.set("正在准备下载…")
        self._set_status("正在下载 Java 运行时…", BLUE)
        self._append_log(
            f"开始{action}：{component.id} → {plan.install_dir}", "muted"
        )
        cancel = self._cancel
        pause = self._pause
        workers = max(1, min(6, self.owner._threads_value()))

        def worker() -> None:
            client = HttpClient(
                source.allowed_hosts,
                strict_redirects=source.strict_redirects,
                logger=lambda message: self.owner._post(
                    "java_dialog_event", "log", message, "muted"
                ),
                segments=max(0, min(8, self.owner._segments_value())),
            )
            try:
                outcome = install_java_runtime(
                    plan,
                    client=client,
                    confirmed=True,
                    workers=workers,
                    progress=lambda progress: self.owner._post(
                        "java_dialog_event", "progress", progress
                    ),
                    log=lambda message, level="info": self.owner._post(
                        "java_dialog_event", "log", message, level
                    ),
                    cancel=cancel,
                    pause=pause,
                )
                self.owner._post(
                    "java_dialog_event", "installed", generation, outcome
                )
            except CancelledError:
                self.owner._post("java_dialog_event", "cancelled", generation)
            except Exception as exc:  # noqa: BLE001
                self.owner._post(
                    "java_dialog_event", "install_failed", generation, str(exc)
                )

        threading.Thread(target=worker, daemon=True, name="java-install").start()

    def _on_progress(self, progress: RuntimeProgress) -> None:
        fraction = (
            min(1.0, progress.done_bytes / progress.total_bytes)
            if progress.total_bytes
            else 0.0
        )
        self.progress.set(fraction)
        percent = fraction * 100.0
        current = progress.current or progress.label
        self._set_status(
            f"下载 {percent:.1f}% · {progress.done_files}/{progress.total_files} 个文件",
            BLUE,
        )
        speed_txt = format_speed(progress.speed_bps)
        if speed_txt == "—":
            speed_txt = progress.label or "0 B/s"
        eta_txt = format_eta(progress.eta_seconds)
        eta_part = f" · 剩 {eta_txt}" if eta_txt != "—" else ""
        self.progress_var.set(
            f"{human_size(progress.done_bytes)} / {human_size(progress.total_bytes)}"
            f" · {speed_txt}{eta_part} · {current[:80]}"
        )
        if progress.done_files < progress.total_files:
            self.cancel_button.configure(state="normal")

    def _on_installed(self, generation: int, outcome: JavaRuntimeOutcome) -> None:
        if generation != self._install_generation:
            return
        self._busy = False
        self._cancel = None
        self._set_busy(False)
        self.progress.set(1.0)
        self.progress_var.set(
            f"完成：下载 {outcome.downloaded_files} 个文件 / "
            f"{human_size(outcome.downloaded_bytes)}，"
            f"跳过 {outcome.skipped_files} 个完整文件。"
        )
        self._set_status("Java 安装完成", ACCENT)
        self._append_log(
            f"安装完成：{outcome.plan.install_dir}；"
            f"下载 {outcome.downloaded_files} 个文件，"
            f"跳过 {outcome.skipped_files} 个完整文件。",
            "success",
        )
        root = outcome.plan.install_root
        self.path_var.set(str(root))
        self._refresh_installed_status(outcome.plan.component)
        self._preferred_component = outcome.plan.component.id
        self.owner._config["java_runtime_dir"] = str(root)
        self.owner._config["java_component"] = outcome.plan.component.id

        used = False
        if outcome.runtime is not None:
            if all(
                not self._same_path(item.path, outcome.java_path)
                for item in self.owner.java_runtimes
            ):
                self.owner.java_runtimes = sorted(
                    [*self.owner.java_runtimes, outcome.runtime],
                    key=lambda item: (item.major, item.version),
                    reverse=True,
                )
        if outcome.runtime is not None and self.use_after_var.get():
            self.owner.java_var.set(str(outcome.java_path))
            self.owner._java_manual = True
            self.owner._java_runtime = outcome.runtime
            self.owner._update_java_hint()
            self.owner._append_log(
                f"已切换到新安装的 Java {outcome.runtime.version}："
                f"{outcome.java_path}",
                "success",
            )
            used = True
        self.owner._save_config()
        self._refresh_info()
        self._update_consent(reset=True)

        if outcome.runtime is None:
            messagebox.showwarning(
                "Java 已安装，但无法运行",
                f"文件已写入：\n{outcome.plan.install_dir}\n\n"
                "但 java.exe 无法启动，可能被安全软件拦截或安装不完整。\n"
                "请尝试“校验选中安装”或换一个安装位置后重新下载。",
                parent=self,
            )
            return
        target_note = (
            "已设为当前 Java，可直接点击“启动游戏”。"
            if used
            else "可在启动页的 Java 一栏选择它，或重新打开本窗口后勾选“下载后使用”。"
        )
        messagebox.showinfo(
            "Java 安装完成",
            f"Java {outcome.runtime.version}\n{outcome.java_path}\n\n{target_note}",
            parent=self,
        )

    def _on_install_failed(self, generation: int, message: str) -> None:
        if generation != self._install_generation:
            return
        self._busy = False
        self._cancel = None
        self._set_busy(False)
        self._set_status("Java 下载失败", RED)
        self.progress_var.set("下载失败；未完成的分片会保留，可重试续传。")
        self._append_log(message, "error")
        messagebox.showerror(
            "Java 下载失败",
            f"{message}\n\n已下载的完整文件会保留；再次点击下载只会补全缺失/损坏部分。",
            parent=self,
        )

    def _on_cancelled(self, generation: int) -> None:
        if generation != self._install_generation:
            return
        self._busy = False
        self._cancel = None
        self._pause = None
        self._set_busy(False)
        self._set_status("已取消下载", YELLOW)
        self.progress_var.set("已取消；本次下载的文件和未完成分片已删除。")
        self._append_log("下载已取消；本次下载的文件和未完成分片已删除。", "warning")

    def _toggle_pause(self) -> None:
        if self._pause is None:
            return
        paused = self._pause.toggle()
        self.pause_button.configure(text="继续" if paused else "暂停")
        if paused:
            self._set_status("已暂停下载", YELLOW)
            self._append_log("Java 下载已暂停，未完成分片会保留。", "warning")
        else:
            self._set_status("正在继续下载…", BLUE)
            self._append_log("继续下载 Java。", "info")

    def _cancel_download(self) -> None:
        if self._cancel is None:
            return
        self._cancel.set()
        self.cancel_button.configure(state="disabled")
        self.pause_button.configure(state="disabled")
        self._set_status("正在取消…", YELLOW)
        self._append_log("正在取消下载…", "warning")

    # -- verify / import / links -----------------------------------

    def _verify_selected(self) -> None:
        if self._busy or self._selected is None:
            return
        root, error = self._effective_root()
        if error or root is None:
            messagebox.showerror("安装位置无效", error or "请选择安装位置", parent=self)
            return
        component = self._selected
        installed = find_installed_runtime(root, component.id)
        if installed is None:
            messagebox.showinfo(
                "尚未安装",
                f"在所选位置没有找到 {component.id}。\n请先确认并下载。",
                parent=self,
            )
            return
        self._set_busy(True)
        self._set_status(f"正在校验 {component.id}…", BLUE)
        self.progress_var.set("正在逐个校验 SHA-1，可能需要几秒…")

        def worker() -> None:
            try:
                report = verify_java_runtime(installed.install_dir)
                self.owner._post(
                    "java_dialog_event", "verify_done", component.id, report
                )
            except Exception as exc:  # noqa: BLE001
                self.owner._post("java_dialog_event", "verify_failed", str(exc))

        threading.Thread(target=worker, daemon=True, name="java-verify").start()

    def _on_verify_done(self, _component_id: str, report) -> None:
        self._set_busy(False)
        text = format_runtime_report(report)
        self._append_log(text, "success" if report.healthy else "warning")
        self.progress_var.set(
            "校验通过。" if report.healthy else "发现缺失/损坏文件；点击“校验并补齐”可只下载这些文件。"
        )
        self._set_status(
            "Java 校验通过" if report.healthy else "Java 校验发现异常",
            ACCENT if report.healthy else RED,
        )
        self._update_consent(reset=True)
        if report.healthy:
            messagebox.showinfo("校验通过", text, parent=self)
        else:
            messagebox.showwarning(
                "Java 安装需要修复",
                text + "\n\n勾选确认后点击“校验并补齐”，只会下载缺失/损坏文件。",
                parent=self,
            )

    def _on_verify_failed(self, message: str) -> None:
        self._set_busy(False)
        self._set_status("Java 校验失败", RED)
        self._append_log(message, "error")
        messagebox.showerror("Java 校验失败", message, parent=self)

    def _import_java(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self,
            title="选择已有的 java.exe",
            filetypes=[("Java executable", "java.exe"), ("All files", "*.*")],
        )
        if not selected:
            return
        self._set_status("正在检测所选 Java…", BLUE)

        def worker() -> None:
            runtime = probe_java(selected)
            self.owner._post("java_dialog_event", "imported", selected, runtime)

        threading.Thread(target=worker, daemon=True, name="java-import").start()

    def _on_imported(self, path_text: str, runtime) -> None:
        if runtime is None:
            self._set_status("所选 Java 无法运行", RED)
            self._append_log(f"无法运行所选 Java：{path_text}", "error")
            messagebox.showerror(
                "无法使用该 Java",
                f"无法运行：\n{path_text}\n\n请选择 JDK/JRE 目录下的 bin\\java.exe。",
                parent=self,
            )
            return
        owner = self.owner
        owner.java_var.set(path_text)
        owner._java_manual = True
        owner._java_runtime = runtime
        owner._update_java_hint()
        owner._save_config()
        self._refresh_info()
        self._set_status(f"已使用 Java {runtime.version}", ACCENT)
        self._append_log(f"已导入 Java {runtime.version}：{path_text}", "success")
        messagebox.showinfo(
            "已选择 Java",
            f"Java {runtime.version}\n{path_text}\n\n启动页会使用这个 Java。",
            parent=self,
        )

    def _open_install_dir(self) -> None:
        root, error = self._effective_root()
        if error or root is None:
            messagebox.showerror("安装位置无效", error or "请选择安装位置", parent=self)
            return
        target = root / self._selected.id if self._selected is not None else root
        if not target.is_dir():
            target = root
        if not target.is_dir():
            messagebox.showinfo(
                "目录尚未创建",
                f"还没有安装任何 Java：\n{target}\n\n确认下载并安装后会创建该目录。",
                parent=self,
            )
            return
        try:
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except OSError as exc:
            messagebox.showerror("无法打开文件夹", f"{target}\n{exc}", parent=self)

    def _show_links(self) -> None:
        major = (
            self.owner.required_java_major
            or (self._selected.java_major if self._selected else None)
            or 17
        )
        url = f"https://adoptium.net/temurin/releases/?os=windows&arch=x64&version={major}"
        try:
            webbrowser.open(url)
            self._append_log(f"已在浏览器打开 Adoptium 下载页：{url}", "info")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("无法打开浏览器", f"{url}\n\n{exc}", parent=self)

    # -- busy / close ----------------------------------------------

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for widget in (
            self.path_entry,
            self.browse_button,
            self.default_button,
            self.import_button,
            self.verify_button,
        ):
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass
        self.source_combo.configure(state="disabled" if busy else "readonly")
        try:
            self.tree.state(["disabled"] if busy else ["!disabled"])
        except tk.TclError:
            pass
        self.consent_check.configure(state="disabled" if busy else "normal")
        self.download_button.configure(state="disabled")
        self.cancel_button.configure(state="normal" if busy else "disabled")
        self.pause_button.configure(state="normal" if busy else "disabled", text="暂停")
        if not busy:
            self._pause = None
            self._update_consent(reset=False)

    def _close(self) -> None:
        if self._busy:
            proceed = messagebox.askyesno(
                "正在下载",
                "Java 正在下载。关闭窗口会取消下载，"
                "本次下载的文件和未完成分片会被删除。\n\n确定关闭？",
                parent=self,
            )
            if not proceed:
                return
            if self._cancel is not None:
                self._cancel.set()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.owner._java_dialog = None
        self.destroy()

    # -- event dispatch -------------------------------------------

    def handle_event(self, kind: str, *payload) -> None:
        if kind == "log":
            self._append_log(payload[0], payload[1] if len(payload) > 1 else "muted")
        elif kind == "catalog_loaded":
            self._on_catalog_loaded(*payload)
        elif kind == "catalog_failed":
            self._on_catalog_failed(*payload)
        elif kind == "manifest_loaded":
            self._on_manifest_loaded(*payload)
        elif kind == "manifest_failed":
            self._on_manifest_failed(*payload)
        elif kind == "progress":
            self._on_progress(payload[0])
        elif kind == "installed":
            self._on_installed(*payload)
        elif kind == "install_failed":
            self._on_install_failed(*payload)
        elif kind == "cancelled":
            self._on_cancelled(*payload)
        elif kind == "verify_done":
            self._on_verify_done(*payload)
        elif kind == "verify_failed":
            self._on_verify_failed(*payload)
        elif kind == "imported":
            self._on_imported(*payload)
