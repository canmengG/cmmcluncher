"""Global settings page: Java runtime, version isolation, GC presets, memory optimization, and download policy."""

from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from ...core.memory import AUTO_MAX_MEMORY_MB, MANUAL_MAX_MEMORY_MB, MANUAL_MIN_MEMORY_MB
from ...core.profiles import LAUNCH_PRESETS, VALID_LAUNCH_PRESETS
from ..theme import (
    ACCENT,
    ACCENT_SOFT,
    BORDER,
    CARD_ALT,
    CARD_HOVER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    SELECT_BG,
    TEXT,
    YELLOW,
    IntStepper,
    make_button,
    make_card,
    make_checkbox,
    make_combo,
    make_entry,
    make_label,
)

PRESET_LABELS: dict[str, str] = {
    key: LAUNCH_PRESETS[key].label for key in VALID_LAUNCH_PRESETS
}
LABEL_TO_PRESET: dict[str, str] = {
    label: key for key, label in PRESET_LABELS.items()
}

REQUIRED_MODE_LABELS: dict[str, str] = {
    "auto": "自动下载",
    "skip": "不下载",
}
LABEL_TO_REQUIRED_MODE: dict[str, str] = {
    label: key for key, label in REQUIRED_MODE_LABELS.items()
}

OPTIONAL_MODE_LABELS: dict[str, str] = {
    "skip": "不下载",
    "auto": "自动下载",
    "ask": "安装时勾选",
}
LABEL_TO_OPTIONAL_MODE: dict[str, str] = {
    label: key for key, label in OPTIONAL_MODE_LABELS.items()
}

_NO_JAVA_PLACEHOLDER = "未检测到本地 Java"


class SettingsPage(ctk.CTkFrame):
    """Dedicated 5th sidebar page grouping Launch Settings and Download Settings."""

    def __init__(self, master: tk.Misc, owner) -> None:
        super().__init__(master, fg_color="transparent")
        self.owner = owner
        self._font = owner._font_family
        self._busy = False
        self._optimizing_memory = False
        self._build()

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            corner_radius=0,
        )
        self.scroll.grid(row=0, column=0, sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

        self._build_launch_card(self.scroll)
        self._build_download_card(self.scroll)
        self.sync_controls()

    def _build_launch_card(self, parent: tk.Misc) -> None:
        owner = self.owner
        card = make_card(parent)
        card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=18, pady=14)
        body.grid_columnconfigure(1, weight=1)

        make_label(
            body,
            "启动设置",
            font_family=self._font,
            size=14,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        make_label(
            body,
            "全局默认运行环境与参数；若在「启动游戏 → 版本设置…」中启用单版本独立配置，单版本设置优先。",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 10))

        # --- 1. Java runtime ---
        make_label(body, "Java 环境", font_family=self._font, size=12).grid(
            row=2, column=0, sticky="w", padx=(0, 14), pady=4
        )
        self.auto_java_check = make_checkbox(
            body,
            "自动选择 Java（按版本要求自动匹配最优 Java）",
            owner.auto_java_var,
            command=self._on_auto_java_toggle,
            font_family=self._font,
            font_size=12,
        )
        self.auto_java_check.grid(row=2, column=1, columnspan=2, sticky="w", pady=4)

        make_label(body, "手动 Java", font_family=self._font, size=12).grid(
            row=3, column=0, sticky="w", padx=(0, 14), pady=4
        )
        self.java_combo = make_combo(
            body,
            owner.java_choice_var,
            [_NO_JAVA_PLACEHOLDER],
            command=self._on_java_choice_selected,
            font_family=self._font,
        )
        self.java_combo.grid(row=3, column=1, sticky="ew", pady=4)

        java_btns = ctk.CTkFrame(body, fg_color="transparent")
        java_btns.grid(row=3, column=2, sticky="e", padx=(8, 0), pady=4)
        self.browse_java_button = make_button(
            java_btns,
            "浏览…",
            owner._browse_java,
            font_family=self._font,
            width=70,
            height=30,
            font_size=11,
        )
        self.browse_java_button.pack(side="left")
        self.redetect_java_button = make_button(
            java_btns,
            "重新检测",
            owner._redetect_java,
            font_family=self._font,
            width=78,
            height=30,
            font_size=11,
        )
        self.redetect_java_button.pack(side="left", padx=(6, 0))
        self.java_manager_button = make_button(
            java_btns,
            "获取 Java…",
            owner._open_java_manager,
            font_family=self._font,
            width=86,
            height=30,
            font_size=11,
        )
        self.java_manager_button.pack(side="left", padx=(6, 0))

        self.java_hint_label = make_label(
            body,
            textvariable=owner.java_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            wraplength=740,
            justify="left",
            anchor="w",
        )
        self.java_hint_label.grid(
            row=4, column=1, columnspan=2, sticky="w", pady=(0, 8)
        )

        # --- 2. Version isolation ---
        make_label(body, "版本隔离", font_family=self._font, size=12).grid(
            row=5, column=0, sticky="w", padx=(0, 14), pady=4
        )
        self.isolation_check = make_checkbox(
            body,
            "版本隔离（每个版本使用独立 versions/<版本> 目录，默认开启）",
            owner.isolation_var,
            command=owner._on_isolation_toggle,
            font_family=self._font,
            font_size=12,
        )
        self.isolation_check.grid(row=5, column=1, columnspan=2, sticky="w", pady=4)

        self.game_dir_hint_label = make_label(
            body,
            textvariable=owner.game_dir_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            wraplength=740,
            justify="left",
            anchor="w",
        )
        self.game_dir_hint_label.grid(
            row=6, column=1, columnspan=2, sticky="w", pady=(0, 10)
        )

        # --- 3. GC preset & custom global JVM args ---
        make_label(body, "GC 预设", font_family=self._font, size=12).grid(
            row=7, column=0, sticky="w", padx=(0, 14), pady=4
        )
        self.preset_combo = make_combo(
            body,
            owner.launch_preset_label_var,
            [PRESET_LABELS[key] for key in VALID_LAUNCH_PRESETS],
            command=self._on_preset_selected,
            width=240,
            font_family=self._font,
        )
        self.preset_combo.grid(row=7, column=1, sticky="w", pady=4)

        self.preset_desc_var = tk.StringVar(value="")
        self.preset_desc_label = make_label(
            body,
            textvariable=self.preset_desc_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            wraplength=740,
            justify="left",
            anchor="w",
        )
        self.preset_desc_label.grid(
            row=8, column=1, columnspan=2, sticky="w", pady=(0, 6)
        )

        make_label(body, "全局 JVM 参数", font_family=self._font, size=12).grid(
            row=9, column=0, sticky="w", padx=(0, 14), pady=4
        )
        self.global_jvm_entry = make_entry(
            body,
            owner.global_jvm_args_var,
            placeholder_text="选择「自定义」GC 预设后可编辑全局 JVM 参数，例如 -XX:+UseG1GC",
            font_family=self._font,
        )
        self.global_jvm_entry.grid(row=9, column=1, columnspan=2, sticky="ew", pady=4)
        self.global_jvm_entry.bind("<FocusOut>", lambda _e: owner._on_settings_changed())
        self.global_jvm_entry.bind("<Return>", lambda _e: owner._on_settings_changed())

        self.preset_jvm_preview_var = tk.StringVar(value="")
        self.preset_jvm_preview_label = make_label(
            body,
            textvariable=self.preset_jvm_preview_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            wraplength=740,
            justify="left",
            anchor="w",
        )
        self.preset_jvm_preview_label.grid(
            row=10, column=1, columnspan=2, sticky="w", pady=(0, 10)
        )

        # --- 4. Physical memory banner, optimization & heap allocation ---
        mem_strip = ctk.CTkFrame(
            body,
            fg_color=CARD_ALT,
            border_color=BORDER,
            border_width=1,
            corner_radius=RADIUS_CONTROL,
        )
        mem_strip.grid(row=11, column=0, columnspan=3, sticky="ew", pady=(2, 8))
        mem_inner = ctk.CTkFrame(mem_strip, fg_color="transparent")
        mem_inner.pack(fill="x", padx=12, pady=8)
        mem_inner.grid_columnconfigure(0, weight=1)

        self.mem_summary_var = tk.StringVar(value="正在检测本机内存…")
        self.mem_summary_label = make_label(
            mem_inner,
            textvariable=self.mem_summary_var,
            font_family=self._font,
            size=12,
            weight="bold",
            text_color=TEXT,
            anchor="w",
        )
        self.mem_summary_label.grid(row=0, column=0, sticky="w")

        btn_box = ctk.CTkFrame(mem_inner, fg_color="transparent")
        btn_box.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.optimize_mem_button = make_button(
            btn_box,
            "立即优化内存",
            self._on_optimize_memory,
            font_family=self._font,
            width=100,
            height=28,
            font_size=11,
        )
        self.optimize_mem_button.pack(side="left", padx=(0, 6))
        self.refresh_mem_button = make_button(
            btn_box,
            "刷新检测",
            self._on_refresh_memory,
            font_family=self._font,
            width=76,
            height=28,
            font_size=11,
        )
        self.refresh_mem_button.pack(side="left", padx=(0, 6))
        self.apply_rec_button = make_button(
            btn_box,
            "采用建议值",
            self._on_apply_recommended,
            font_family=self._font,
            width=86,
            height=28,
            font_size=11,
        )
        self.apply_rec_button.pack(side="left")

        self.mem_opt_hint_var = tk.StringVar(value="")
        self.mem_opt_hint_label = make_label(
            mem_inner,
            textvariable=self.mem_opt_hint_var,
            font_family=self._font,
            size=11,
            text_color=ACCENT,
            anchor="w",
        )
        self.mem_opt_hint_label.grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )
        self.mem_opt_hint_label.grid_remove()

        # Auto memory toggle
        make_label(body, "游戏内存", font_family=self._font, size=12).grid(
            row=12, column=0, sticky="w", padx=(0, 14), pady=4
        )
        self.auto_memory_check = make_checkbox(
            body,
            f"自动分配游戏内存（512 MB 对齐，上限 {AUTO_MAX_MEMORY_MB} MB）",
            owner.auto_memory_var,
            command=self._on_auto_memory_toggle,
            font_family=self._font,
            font_size=12,
        )
        self.auto_memory_check.grid(row=12, column=1, columnspan=2, sticky="w", pady=4)

        # Pre-launch memory optimization toggle
        make_label(body, "内存优化", font_family=self._font, size=12).grid(
            row=13, column=0, sticky="w", padx=(0, 14), pady=4
        )
        self.mem_opt_on_launch_check = make_checkbox(
            body,
            "内存优化（启动前自动整理系统内存，免管理员权限、不终止进程）",
            owner.memory_optimize_on_launch_var,
            command=owner._on_settings_changed,
            font_family=self._font,
            font_size=12,
        )
        self.mem_opt_on_launch_check.grid(
            row=13, column=1, columnspan=2, sticky="w", pady=4
        )

        # Manual memory stepper
        make_label(body, "手动内存", font_family=self._font, size=12).grid(
            row=14, column=0, sticky="w", padx=(0, 14), pady=4
        )
        manual_row = ctk.CTkFrame(body, fg_color="transparent")
        manual_row.grid(row=14, column=1, columnspan=2, sticky="ew", pady=4)
        self.manual_memory_spin = IntStepper(
            manual_row,
            owner.memory_var,
            from_=MANUAL_MIN_MEMORY_MB,
            to=MANUAL_MAX_MEMORY_MB,
            increment=512,
            entry_width=70,
            font_family=self._font,
            command=owner._on_manual_memory_change,
        )
        self.manual_memory_spin.pack(side="left")
        make_label(
            manual_row,
            "MB（关闭“自动分配游戏内存”后生效）",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).pack(side="left", padx=(8, 0))

        self.memory_warning_var = tk.StringVar(value="")
        self.memory_warning_label = make_label(
            body,
            textvariable=self.memory_warning_var,
            font_family=self._font,
            size=11,
            text_color=YELLOW,
            wraplength=740,
            justify="left",
            anchor="w",
        )
        self.memory_warning_label.grid(
            row=15, column=1, columnspan=2, sticky="w", pady=(2, 0)
        )
        self.memory_warning_label.grid_remove()

    def _build_download_card(self, parent: tk.Misc) -> None:
        owner = self.owner
        card = make_card(parent)
        card.grid(row=1, column=0, sticky="ew")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=18, pady=14)
        body.grid_columnconfigure(1, weight=1)

        make_label(
            body,
            "下载设置",
            font_family=self._font,
            size=14,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        make_label(
            body,
            "控制内容中心 Mod / 资源安装时的前置依赖解析与入队方式（支持 Modrinth 与 CurseForge）。",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 10))

        # Required dependencies policy
        make_label(body, "必需前置", font_family=self._font, size=12).grid(
            row=2, column=0, sticky="w", padx=(0, 14), pady=5
        )
        req_row = ctk.CTkFrame(body, fg_color="transparent")
        req_row.grid(row=2, column=1, columnspan=2, sticky="w", pady=5)
        self.req_dep_switch = ctk.CTkSegmentedButton(
            req_row,
            values=list(REQUIRED_MODE_LABELS.values()),
            variable=owner.dep_required_label_var,
            command=self._on_dep_setting_changed,
            height=30,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            selected_color=ACCENT_SOFT,
            selected_hover_color=SELECT_BG,
            unselected_color=CARD_ALT,
            unselected_hover_color=CARD_HOVER,
            text_color=TEXT,
            font=ctk.CTkFont(family=self._font, size=12, weight="bold"),
        )
        self.req_dep_switch.pack(side="left")
        make_label(
            req_row,
            "自动解析并下载缺少的必需前置（自动跳过已安装和内置项）",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).pack(side="left", padx=(12, 0))

        # Optional dependencies policy
        make_label(body, "可选前置", font_family=self._font, size=12).grid(
            row=3, column=0, sticky="w", padx=(0, 14), pady=5
        )
        opt_row = ctk.CTkFrame(body, fg_color="transparent")
        opt_row.grid(row=3, column=1, columnspan=2, sticky="w", pady=5)
        self.opt_dep_switch = ctk.CTkSegmentedButton(
            opt_row,
            values=list(OPTIONAL_MODE_LABELS.values()),
            variable=owner.dep_optional_label_var,
            command=self._on_dep_setting_changed,
            height=30,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            selected_color=ACCENT_SOFT,
            selected_hover_color=SELECT_BG,
            unselected_color=CARD_ALT,
            unselected_hover_color=CARD_HOVER,
            text_color=TEXT,
            font=ctk.CTkFont(family=self._font, size=12, weight="bold"),
        )
        self.opt_dep_switch.pack(side="left")
        make_label(
            opt_row,
            "可选扩展组件默认跳过，也可设为自动下载或在安装时勾选",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).pack(side="left", padx=(12, 0))

        # Auto select best version without popup
        make_label(body, "快捷入队", font_family=self._font, size=12).grid(
            row=4, column=0, sticky="w", padx=(0, 14), pady=6
        )
        self.auto_select_check = make_checkbox(
            body,
            "自动适配最优版本并免弹窗直接入队（仍可通过「自定义安装…」手动勾选与换版本）",
            owner.auto_select_best_version_var,
            command=owner._on_settings_changed,
            font_family=self._font,
            font_size=12,
        )
        self.auto_select_check.grid(row=4, column=1, columnspan=2, sticky="w", pady=6)

        # Depth limit + multithread sync
        make_label(body, "解析与并发", font_family=self._font, size=12).grid(
            row=5, column=0, sticky="w", padx=(0, 14), pady=6
        )
        perf_row = ctk.CTkFrame(body, fg_color="transparent")
        perf_row.grid(row=5, column=1, columnspan=2, sticky="w", pady=6)

        make_label(perf_row, "最大递归层数", font_family=self._font, size=12).pack(
            side="left"
        )
        self.dep_depth_spin = IntStepper(
            perf_row,
            owner.dep_max_depth_var,
            from_=1,
            to=5,
            increment=1,
            entry_width=40,
            font_family=self._font,
            command=owner._on_settings_changed,
        )
        self.dep_depth_spin.pack(side="left", padx=(8, 22))

        make_label(perf_row, "多线程下载", font_family=self._font, size=12).pack(
            side="left"
        )
        self.settings_threads_spin = IntStepper(
            perf_row,
            owner.threads_var,
            from_=1,
            to=16,
            increment=1,
            entry_width=44,
            font_family=self._font,
            command=owner._on_settings_changed,
        )
        self.settings_threads_spin.pack(side="left", padx=(8, 8))
        make_label(
            perf_row,
            "（1–16，与「下载 / 安装」页同步）",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).pack(side="left")

        self.saved_hint_var = tk.StringVar(value="")
        self.saved_hint_label = make_label(
            body,
            textvariable=self.saved_hint_var,
            font_family=self._font,
            size=11,
            text_color=ACCENT,
            anchor="w",
        )
        self.saved_hint_label.grid(
            row=6, column=1, columnspan=2, sticky="w", pady=(6, 0)
        )

    # ------------------------------------------------------------------
    # Handlers & sync
    # ------------------------------------------------------------------

    def _on_auto_java_toggle(self) -> None:
        self.sync_controls()
        self.owner._on_auto_java_toggle()

    def _on_java_choice_selected(self, label: str) -> None:
        self.owner._on_java_choice_selected(label)

    def _on_preset_selected(self, _label: str) -> None:
        self.sync_controls()
        self.owner._on_settings_changed()

    def _on_auto_memory_toggle(self) -> None:
        self.sync_controls()
        self.owner._on_settings_changed()

    def _on_dep_setting_changed(self, _label: str) -> None:
        self.owner._on_settings_changed()

    def _on_optimize_memory(self) -> None:
        self.owner.optimize_memory_async()

    def _on_refresh_memory(self) -> None:
        self.owner.refresh_system_memory(redetect=True)
        self.owner.sync_memory_ui()

    def _on_apply_recommended(self) -> None:
        rec = self.owner.recommended_memory_for_current_version()
        self.owner.memory_var.set(str(rec))
        self.owner._on_manual_memory_change()
        self.saved_hint_var.set(f"已将手动内存设为建议值 {rec} MB")

    def on_tab_shown(self) -> None:
        self.owner.refresh_system_memory(redetect=True)
        self.sync_controls()
        self.owner.sync_memory_ui()

    def set_java_choices(self, labels: list[str], selected: str = "") -> None:
        values = labels if labels else [_NO_JAVA_PLACEHOLDER]
        self.java_combo.configure(values=values)
        if selected and selected in values:
            self.owner.java_choice_var.set(selected)
        elif not labels:
            self.owner.java_choice_var.set(_NO_JAVA_PLACEHOLDER)
        elif self.owner.java_choice_var.get() not in values:
            self.owner.java_choice_var.set(values[0])

    def set_java_hint_color(self, color: str | tuple[str, str]) -> None:
        self.java_hint_label.configure(text_color=color)

    def set_memory_opt_status(self, text: str, *, optimizing: bool = False) -> None:
        self._optimizing_memory = optimizing
        if optimizing:
            self.optimize_mem_button.configure(state="disabled", text="优化中…")
        else:
            self.optimize_mem_button.configure(
                state="disabled" if self._busy else "normal", text="立即优化内存"
            )
        if text:
            self.mem_opt_hint_var.set(text)
            self.mem_opt_hint_label.grid()
        else:
            self.mem_opt_hint_var.set("")
            self.mem_opt_hint_label.grid_remove()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.sync_controls()

    def sync_controls(self) -> None:
        owner = self.owner
        preset_id = owner.current_launch_preset_id()
        preset = LAUNCH_PRESETS[preset_id]
        self.preset_desc_var.set(preset.description)
        is_custom = preset_id == "custom"
        self.global_jvm_entry.configure(state="normal" if is_custom else "disabled")
        if is_custom:
            self.preset_jvm_preview_var.set(
                "当前使用自定义全局 JVM 参数（留空表示不附加额外参数）。"
            )
        else:
            self.preset_jvm_preview_var.set(f"预设参数：{preset.jvm_args}")

        auto_mem = bool(owner.auto_memory_var.get())
        self.manual_memory_spin.configure(state="disabled" if auto_mem else "normal")

        auto_java = bool(owner.auto_java_var.get())
        manual_java_disabled = auto_java or self._busy
        self.java_combo.configure(
            state="disabled" if manual_java_disabled else "readonly"
        )
        self.browse_java_button.configure(
            state="disabled" if manual_java_disabled else "normal"
        )
        self.redetect_java_button.configure(
            state="disabled" if self._busy else "normal"
        )
        self.java_manager_button.configure(
            state="disabled" if self._busy else "normal"
        )
        self.auto_java_check.configure(state="disabled" if self._busy else "normal")
        self.isolation_check.configure(state="disabled" if self._busy else "normal")
        if not self._optimizing_memory:
            self.optimize_mem_button.configure(
                state="disabled" if self._busy else "normal"
            )

    def update_memory_display(
        self,
        summary_text: str,
        warning_text: str | None,
    ) -> None:
        self.mem_summary_var.set(summary_text)
        if warning_text:
            self.memory_warning_var.set(warning_text)
            self.memory_warning_label.grid()
        else:
            self.memory_warning_var.set("")
            self.memory_warning_label.grid_remove()

    def refresh_theme(self) -> None:
        # CTk widgets use dual-mode tuples and update automatically.
        pass
