"""Launch page: game directory, version selection, account, Java, and launch action."""

from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from ..theme import (
    ACCENT,
    MUTED,
    TEXT,
    IntStepper,
    make_button,
    make_card,
    make_checkbox,
    make_combo,
    make_entry,
    make_label,
)


class LaunchPage(ctk.CTkFrame):
    """Primary launch view with two clean cards and a prominent launch bar."""

    def __init__(self, master: tk.Misc, owner) -> None:
        super().__init__(master, fg_color="transparent")
        self.owner = owner
        self._font = owner._font_family
        self._build()

    def _build(self) -> None:
        owner = self.owner
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Card 1: Game directory & installed version
        dir_card = make_card(self)
        dir_card.grid(row=0, column=0, sticky="ew")
        dir_body = ctk.CTkFrame(dir_card, fg_color="transparent")
        dir_body.pack(fill="x", padx=18, pady=14)
        dir_body.grid_columnconfigure(1, weight=1)

        make_label(
            dir_body,
            "游戏目录与版本",
            font_family=self._font,
            size=14,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        make_label(dir_body, "游戏目录", font_family=self._font, size=12).grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=4
        )
        owner.game_dir_entry = make_entry(
            dir_body,
            owner.game_dir_var,
            placeholder_text="选择包含 versions、libraries、assets 的目录",
            font_family=self._font,
        )
        owner.game_dir_entry.grid(row=1, column=1, sticky="ew", pady=4)
        owner.game_dir_entry.bind(
            "<Return>", lambda _e: owner._load_game_dir(owner.game_dir_var.get())
        )
        owner.browse_game_button = make_button(
            dir_body, "浏览…", owner._browse_game_dir, font_family=self._font, width=88
        )
        owner.browse_game_button.grid(row=1, column=2, sticky="e", padx=(8, 0), pady=4)

        make_label(
            dir_body,
            "选择包含 versions、libraries、assets 的文件夹",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=2, column=1, columnspan=2, sticky="w", pady=(0, 8))

        make_label(dir_body, "游戏版本", font_family=self._font, size=12).grid(
            row=3, column=0, sticky="w", padx=(0, 12), pady=4
        )
        owner.version_combo = make_combo(
            dir_body,
            owner.version_var,
            [""],
            command=lambda _v: owner._on_version_change(),
            font_family=self._font,
        )
        owner.version_combo.grid(row=3, column=1, sticky="ew", pady=4)
        version_buttons = ctk.CTkFrame(dir_body, fg_color="transparent")
        version_buttons.grid(row=3, column=2, sticky="e", padx=(8, 0), pady=4)
        owner.refresh_button = make_button(
            version_buttons, "刷新", owner._refresh_versions, font_family=self._font, width=64
        )
        owner.refresh_button.pack(side="left")
        owner.version_profile_button = make_button(
            version_buttons,
            "版本设置…",
            owner._open_version_profile,
            font_family=self._font,
            width=92,
        )
        owner.version_profile_button.pack(side="left", padx=(6, 0))
        owner.manage_versions_button = make_button(
            version_buttons,
            "版本管理…",
            owner._open_version_manager,
            font_family=self._font,
            width=92,
        )
        owner.manage_versions_button.pack(side="left", padx=(6, 0))

        owner.version_hint_label = make_label(
            dir_body,
            textvariable=owner.version_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            wraplength=760,
            justify="left",
            anchor="w",
        )
        owner.version_hint_label.grid(row=4, column=1, columnspan=2, sticky="w", pady=(2, 0))

        owner.profile_badge_label = make_label(
            dir_body,
            textvariable=owner.profile_badge_var,
            font_family=self._font,
            size=11,
            text_color=ACCENT,
            anchor="w",
        )
        owner.profile_badge_label.grid(row=5, column=1, columnspan=2, sticky="w", pady=(2, 0))
        owner.profile_badge_label.grid_remove()

        # Card 2: Account, Java & runtime options
        env_card = make_card(self)
        env_card.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        env_body = ctk.CTkFrame(env_card, fg_color="transparent")
        env_body.pack(fill="x", padx=18, pady=14)
        env_body.grid_columnconfigure(1, weight=1)

        make_label(
            env_body,
            "账户与运行环境",
            font_family=self._font,
            size=14,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        make_label(env_body, "账户", font_family=self._font, size=12).grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=4
        )
        account_row = ctk.CTkFrame(env_body, fg_color="transparent")
        account_row.grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)
        owner.account_label = make_label(
            account_row,
            textvariable=owner.account_var,
            font_family=self._font,
            size=12,
            weight="bold",
            text_color=TEXT,
            anchor="w",
        )
        owner.account_label.pack(side="left")
        owner.ms_logout_button = make_button(
            account_row, "退出登录", owner._logout_ms, font_family=self._font, width=88
        )
        owner.ms_logout_button.pack(side="right")
        owner.ms_login_button = make_button(
            account_row, "微软登录…", owner._open_ms_login, font_family=self._font, width=102
        )
        owner.ms_login_button.pack(side="right", padx=(0, 6))

        make_label(env_body, "玩家名", font_family=self._font, size=12).grid(
            row=2, column=0, sticky="w", padx=(0, 12), pady=4
        )
        owner.username_entry = make_entry(
            env_body, owner.username_var, font_family=self._font
        )
        owner.username_entry.grid(row=2, column=1, sticky="ew", pady=4)
        make_label(
            env_body,
            "离线账户用户名；微软登录后自动使用正版档案",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=2, column=2, sticky="w", padx=(10, 0), pady=4)

        make_label(env_body, "Java", font_family=self._font, size=12).grid(
            row=3, column=0, sticky="w", padx=(0, 12), pady=4
        )
        owner.java_entry = make_entry(
            env_body,
            owner.java_var,
            placeholder_text="自动检测或选择 java.exe",
            font_family=self._font,
        )
        owner.java_entry.grid(row=3, column=1, sticky="ew", pady=4)
        java_buttons = ctk.CTkFrame(env_body, fg_color="transparent")
        java_buttons.grid(row=3, column=2, sticky="e", padx=(8, 0), pady=4)
        owner.browse_java_button = make_button(
            java_buttons, "浏览…", owner._browse_java, font_family=self._font, width=74
        )
        owner.browse_java_button.pack(side="left")
        owner.auto_java_button = make_button(
            java_buttons, "自动检测", owner._auto_java, font_family=self._font, width=86
        )
        owner.auto_java_button.pack(side="left", padx=(6, 0))
        owner.java_manager_button = make_button(
            java_buttons,
            "获取 Java…",
            owner._open_java_manager,
            font_family=self._font,
            width=96,
        )
        owner.java_manager_button.pack(side="left", padx=(6, 0))

        owner.java_hint_label = make_label(
            env_body,
            textvariable=owner.java_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            wraplength=760,
            justify="left",
            anchor="w",
        )
        owner.java_hint_label.grid(row=4, column=1, columnspan=2, sticky="w", pady=(0, 8))

        make_label(env_body, "内存", font_family=self._font, size=12).grid(
            row=5, column=0, sticky="w", padx=(0, 12), pady=4
        )
        runtime_row = ctk.CTkFrame(env_body, fg_color="transparent")
        runtime_row.grid(row=5, column=1, columnspan=2, sticky="ew", pady=4)
        owner.memory_spin = IntStepper(
            runtime_row,
            owner.memory_var,
            from_=512,
            to=65536,
            increment=512,
            entry_width=64,
            font_family=self._font,
            command=owner._on_manual_memory_change,
        )
        owner.memory_spin.pack(side="left")
        make_label(
            runtime_row, "MB", font_family=self._font, size=12, text_color=MUTED
        ).pack(side="left", padx=(8, 22))
        owner.isolation_check = make_checkbox(
            runtime_row,
            "版本隔离（游戏目录使用 versions/<版本>）",
            owner.isolation_var,
            command=owner._on_isolation_toggle,
            font_family=self._font,
            font_size=12,
        )
        owner.isolation_check.pack(side="left")

        owner.memory_hint_label = make_label(
            env_body,
            textvariable=owner.memory_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            wraplength=760,
            justify="left",
            anchor="w",
        )
        owner.memory_hint_label.grid(row=6, column=1, columnspan=2, sticky="w", pady=(2, 0))

        owner.game_dir_hint_label = make_label(
            env_body,
            textvariable=owner.game_dir_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
        )
        owner.game_dir_hint_label.grid(row=7, column=1, columnspan=2, sticky="w", pady=(4, 0))

        # Spacer pushes the launch action bar cleanly toward the bottom
        spacer = ctk.CTkFrame(self, fg_color="transparent")
        spacer.grid(row=2, column=0, sticky="nsew")

        # Bottom launch action card
        action_card = make_card(self)
        action_card.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        actions = ctk.CTkFrame(action_card, fg_color="transparent")
        actions.pack(fill="x", padx=18, pady=12)
        actions.grid_columnconfigure(1, weight=1)

        owner.status_dot = ctk.CTkFrame(
            actions, width=10, height=10, corner_radius=5, fg_color=MUTED
        )
        owner.status_dot.grid(row=0, column=0, padx=(2, 10))
        owner.status_label = make_label(
            actions,
            textvariable=owner.status_var,
            font_family=self._font,
            size=13,
            text_color=MUTED,
            anchor="w",
        )
        owner.status_label.grid(row=0, column=1, sticky="w")

        owner.stop_game_button = make_button(
            actions,
            "结束游戏",
            owner._stop_game,
            danger=True,
            width=104,
            height=42,
            font_family=self._font,
            font_size=13,
        )
        owner.stop_game_button.grid(row=0, column=2, sticky="e", padx=(0, 10))
        owner.stop_game_button.grid_remove()

        owner.launch_button = make_button(
            actions,
            "启动游戏",
            owner._launch,
            primary=True,
            width=168,
            height=42,
            font_family=self._font,
            font_size=14,
        )
        owner.launch_button.grid(row=0, column=3, sticky="e")
