"""Per-version launch profile modal dialog."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ...core.errors import LauncherError
from ...core.profiles import (
    JVM_PRESETS,
    MAX_MEMORY_MB,
    MIN_MEMORY_MB,
    VersionProfile,
    delete_version_profile,
    parse_jvm_args,
    profile_path,
    save_version_profile,
    validate_server_address,
)
from ..theme import (
    ACCENT,
    BG,
    BORDER,
    CARD,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    TEXT,
    IntStepper,
    apply_window_icon,
    center_toplevel,
    make_button,
    make_card,
    make_checkbox,
    make_entry,
    make_label,
)


class VersionProfileDialog(ctk.CTkToplevel):
    """Edit per-version memory, Java, JVM flags, resolution, and server settings."""

    def __init__(self, owner, summary=None, profile: VersionProfile | None = None) -> None:
        super().__init__(owner)
        self.owner = owner
        self._font = owner._font_family
        self._summary = summary or owner.selected_version
        if self._summary is None:
            raise LauncherError("请先选择一个已安装版本。")
        self._profile = profile if profile is not None else getattr(
            owner, "_version_profile", VersionProfile()
        )

        self.title(f"版本设置 · {self._summary.version_id}")
        self.configure(fg_color=BG)
        self.minsize(620, 560)
        self.transient(owner)
        self.grab_set()
        from ..window import resource_path

        apply_window_icon(self, resource_path)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_vars()
        self._build_ui()
        self._sync_states()
        center_toplevel(self, owner, 680, 620)

    def _build_vars(self) -> None:
        p = self._profile
        default_mem = getattr(self.owner, "memory_var", None)
        try:
            fallback_mem = int(str(default_mem.get()).strip()) if default_mem else 2048
        except (TypeError, ValueError):
            fallback_mem = 2048
        fallback_mem = max(MIN_MEMORY_MB, min(MAX_MEMORY_MB, fallback_mem))

        self.enabled_var = tk.BooleanVar(value=bool(p.enabled))
        self.override_mem_var = tk.BooleanVar(value=p.memory_mb is not None)
        self.memory_var = tk.StringVar(
            value=str(p.memory_mb if p.memory_mb is not None else fallback_mem)
        )
        self.java_var = tk.StringVar(value=p.java_path)
        self.custom_res_var = tk.BooleanVar(value=bool(p.custom_resolution))
        self.width_var = tk.StringVar(value=str(p.window_width))
        self.height_var = tk.StringVar(value=str(p.window_height))
        self.fullscreen_var = tk.BooleanVar(value=bool(p.fullscreen))
        self.server_var = tk.StringVar(value=p.quick_play_server)

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        header.grid_columnconfigure(0, weight=1)
        make_label(
            header,
            f"版本独立设置 · {self._summary.version_id}",
            font_family=self._font,
            size=16,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        make_label(
            header,
            f"保存路径：versions/{self._summary.folder_name}/{profile_path(self._summary).name}（未填写项自动继承全局设置）",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=1, column=0, sticky="w", pady=(3, 0))

        body_card = make_card(self)
        body_card.grid(row=1, column=0, sticky="nsew", padx=20)
        body = ctk.CTkFrame(body_card, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=16)
        body.grid_columnconfigure(1, weight=1)

        self.enable_check = make_checkbox(
            body,
            "启用此版本独立配置（关闭时保留文件内容但启动使用全局默认）",
            self.enabled_var,
            command=self._sync_states,
            font_family=self._font,
            font_size=12,
        )
        self.enable_check.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))

        # Memory override
        self.mem_check = make_checkbox(
            body,
            "独立内存",
            self.override_mem_var,
            command=self._sync_states,
            font_family=self._font,
            font_size=12,
        )
        self.mem_check.grid(row=1, column=0, sticky="w", padx=(0, 12), pady=6)
        mem_row = ctk.CTkFrame(body, fg_color="transparent")
        mem_row.grid(row=1, column=1, columnspan=2, sticky="ew", pady=6)
        self.memory_spin = IntStepper(
            mem_row,
            self.memory_var,
            from_=MIN_MEMORY_MB,
            to=32768,
            increment=512,
            entry_width=64,
            font_family=self._font,
        )
        self.memory_spin.pack(side="left")
        make_label(
            mem_row, "MB（未勾选时使用启动页全局内存）", font_family=self._font, size=11, text_color=MUTED
        ).pack(side="left", padx=(8, 0))

        # Java override
        make_label(body, "独立 Java", font_family=self._font, size=12).grid(
            row=2, column=0, sticky="w", padx=(0, 12), pady=6
        )
        self.java_entry = make_entry(
            body,
            self.java_var,
            placeholder_text="留空继承全局 / 自动匹配 java.exe",
            font_family=self._font,
        )
        self.java_entry.grid(row=2, column=1, sticky="ew", pady=6)
        java_btns = ctk.CTkFrame(body, fg_color="transparent")
        java_btns.grid(row=2, column=2, sticky="e", padx=(8, 0), pady=6)
        self.browse_java_btn = make_button(
            java_btns, "浏览…", self._browse_java, font_family=self._font, width=72
        )
        self.browse_java_btn.pack(side="left")
        self.clear_java_btn = make_button(
            java_btns, "清空", lambda: self.java_var.set(""), font_family=self._font, width=60
        )
        self.clear_java_btn.pack(side="left", padx=(6, 0))

        # Custom JVM args
        make_label(body, "自定义 JVM", font_family=self._font, size=12).grid(
            row=3, column=0, sticky="nw", padx=(0, 12), pady=(8, 4)
        )
        jvm_col = ctk.CTkFrame(body, fg_color="transparent")
        jvm_col.grid(row=3, column=1, columnspan=2, sticky="ew", pady=(8, 4))
        jvm_col.grid_columnconfigure(0, weight=1)
        self.jvm_text = ctk.CTkTextbox(
            jvm_col,
            height=78,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT,
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
        )
        self.jvm_text.grid(row=0, column=0, sticky="ew")
        if self._profile.custom_jvm_args:
            self.jvm_text.insert("1.0", self._profile.custom_jvm_args)

        preset_row = ctk.CTkFrame(jvm_col, fg_color="transparent")
        preset_row.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        make_label(
            preset_row, "快捷预设：", font_family=self._font, size=11, text_color=MUTED
        ).pack(side="left")
        self._preset_buttons: list[ctk.CTkButton] = []
        for label, flags in JVM_PRESETS.items():
            btn = make_button(
                preset_row,
                label,
                lambda f=flags: self._apply_jvm_preset(f),
                font_family=self._font,
                height=26,
                font_size=11,
            )
            btn.pack(side="left", padx=(4, 0))
            self._preset_buttons.append(btn)
        clear_jvm_btn = make_button(
            preset_row,
            "清空参数",
            self._clear_jvm_args,
            font_family=self._font,
            height=26,
            font_size=11,
        )
        clear_jvm_btn.pack(side="right")
        self._preset_buttons.append(clear_jvm_btn)

        # Resolution & Fullscreen
        self.res_check = make_checkbox(
            body,
            "自定义分辨率",
            self.custom_res_var,
            command=self._sync_states,
            font_family=self._font,
            font_size=12,
        )
        self.res_check.grid(row=4, column=0, sticky="w", padx=(0, 12), pady=8)
        res_row = ctk.CTkFrame(body, fg_color="transparent")
        res_row.grid(row=4, column=1, columnspan=2, sticky="ew", pady=8)
        self.width_entry = make_entry(
            res_row, self.width_var, width=82, font_family=self._font
        )
        self.width_entry.pack(side="left")
        make_label(res_row, "×", font_family=self._font, size=13, text_color=MUTED).pack(
            side="left", padx=8
        )
        self.height_entry = make_entry(
            res_row, self.height_var, width=82, font_family=self._font
        )
        self.height_entry.pack(side="left")
        self.fullscreen_check = make_checkbox(
            res_row,
            "全屏启动 (--fullscreen)",
            self.fullscreen_var,
            font_family=self._font,
            font_size=12,
        )
        self.fullscreen_check.pack(side="left", padx=(22, 0))

        # Quick play server
        make_label(body, "直连服务器", font_family=self._font, size=12).grid(
            row=5, column=0, sticky="w", padx=(0, 12), pady=6
        )
        self.server_entry = make_entry(
            body,
            self.server_var,
            placeholder_text="可选：例如 play.example.com 或 play.example.com:25565",
            font_family=self._font,
        )
        self.server_entry.grid(row=5, column=1, columnspan=2, sticky="ew", pady=6)
        make_label(
            body,
            "1.20+ 自动使用 --quickPlayMultiplayer，1.19.4 及更早版本自动使用 --server / --port。",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=6, column=1, columnspan=2, sticky="w", pady=(2, 0))

        # Bottom action buttons
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=20, pady=14)
        self.reset_button = make_button(
            footer,
            "恢复继承全局",
            self._reset_to_global,
            danger=True,
            font_family=self._font,
            width=120,
        )
        self.reset_button.pack(side="left")
        self.save_button = make_button(
            footer,
            "保存配置",
            self._save,
            primary=True,
            font_family=self._font,
            width=112,
        )
        self.save_button.pack(side="right")
        make_button(
            footer,
            "取消",
            self._on_close,
            font_family=self._font,
            width=84,
        ).pack(side="right", padx=(0, 8))

    def _sync_states(self) -> None:
        enabled = bool(self.enabled_var.get())
        base_state = "normal" if enabled else "disabled"
        for widget in (
            self.mem_check,
            self.java_entry,
            self.browse_java_btn,
            self.clear_java_btn,
            self.jvm_text,
            self.res_check,
            self.fullscreen_check,
            self.server_entry,
        ):
            widget.configure(state=base_state)
        for btn in self._preset_buttons:
            btn.configure(state=base_state)
        self.memory_spin.configure(
            state="normal" if (enabled and self.override_mem_var.get()) else "disabled"
        )
        res_state = "normal" if (enabled and self.custom_res_var.get()) else "disabled"
        self.width_entry.configure(state=res_state)
        self.height_entry.configure(state=res_state)

    def _browse_java(self) -> None:
        selected = filedialog.askopenfilename(
            title="选择此版本专用的 java.exe",
            filetypes=[("Java executable", "java.exe"), ("All files", "*.*")],
            parent=self,
        )
        if selected:
            self.java_var.set(selected)

    def _apply_jvm_preset(self, flags: str) -> None:
        self.jvm_text.delete("1.0", "end")
        self.jvm_text.insert("1.0", flags)

    def _clear_jvm_args(self) -> None:
        self.jvm_text.delete("1.0", "end")

    def _collect_profile(self) -> VersionProfile:
        memory_mb: int | None = None
        if self.override_mem_var.get():
            try:
                memory_mb = int(str(self.memory_var.get()).strip())
            except ValueError as exc:
                raise LauncherError("独立内存需为 512 到 65536 之间的整数 MB。") from exc

        try:
            width = int(str(self.width_var.get()).strip())
            height = int(str(self.height_var.get()).strip())
        except ValueError as exc:
            raise LauncherError("窗口分辨率宽高必须是整数。") from exc

        jvm_raw = " ".join(self.jvm_text.get("1.0", "end-1c").splitlines()).strip()
        parse_jvm_args(jvm_raw)
        validate_server_address(self.server_var.get())

        return VersionProfile(
            enabled=bool(self.enabled_var.get()),
            memory_mb=memory_mb,
            java_path=self.java_var.get().strip(),
            custom_jvm_args=jvm_raw,
            custom_resolution=bool(self.custom_res_var.get()),
            window_width=width,
            window_height=height,
            fullscreen=bool(self.fullscreen_var.get()),
            quick_play_server=self.server_var.get().strip(),
        ).validated()

    def _save(self) -> None:
        try:
            profile = self._collect_profile()
            save_version_profile(self._summary, profile)
        except LauncherError as exc:
            messagebox.showerror("配置无效", str(exc), parent=self)
            return
        self._profile = profile
        if hasattr(self.owner, "_on_version_profile_saved"):
            self.owner._on_version_profile_saved(profile)
        self._on_close()

    def _reset_to_global(self) -> None:
        try:
            delete_version_profile(self._summary)
        except LauncherError as exc:
            messagebox.showerror("重置失败", str(exc), parent=self)
            return
        reset_profile = VersionProfile()
        self._profile = reset_profile
        if hasattr(self.owner, "_on_version_profile_saved"):
            self.owner._on_version_profile_saved(reset_profile)
        self._on_close()

    def _on_close(self) -> None:
        if getattr(self.owner, "_profile_dialog", None) is self:
            self.owner._profile_dialog = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
