"""Launch page: game directory, version selection, account, concise runtime summary, and launch action."""

from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from ..theme import (
    ACCENT,
    BORDER,
    MUTED,
    TEXT,
    make_button,
    make_card,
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

        # Card 2: Account & concise single-line runtime summary
        account_card = make_card(self)
        account_card.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        acct_body = ctk.CTkFrame(account_card, fg_color="transparent")
        acct_body.pack(fill="x", padx=18, pady=14)
        acct_body.grid_columnconfigure(1, weight=1)

        make_label(
            acct_body,
            "账户",
            font_family=self._font,
            size=14,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        make_label(acct_body, "账户", font_family=self._font, size=12).grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=4
        )
        account_row = ctk.CTkFrame(acct_body, fg_color="transparent")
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

        make_label(acct_body, "玩家名", font_family=self._font, size=12).grid(
            row=2, column=0, sticky="w", padx=(0, 12), pady=4
        )
        owner.username_entry = make_entry(
            acct_body, owner.username_var, font_family=self._font
        )
        owner.username_entry.grid(row=2, column=1, sticky="ew", pady=4)
        make_label(
            acct_body,
            "离线账户用户名；微软登录后自动使用正版档案",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=2, column=2, sticky="w", padx=(10, 0), pady=4)

        # Subtle divider + single-line read-only runtime summary (alerts + quick buttons only on Java issue)
        divider = ctk.CTkFrame(acct_body, height=1, fg_color=BORDER)
        divider.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(12, 10))

        self.env_summary_row = ctk.CTkFrame(acct_body, fg_color="transparent")
        self.env_summary_row.grid(row=4, column=0, columnspan=3, sticky="ew")
        self.env_summary_row.grid_columnconfigure(0, weight=1)

        self.env_summary_label = make_label(
            self.env_summary_row,
            textvariable=owner.launch_env_summary_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
            justify="left",
        )
        self.env_summary_label.grid(row=0, column=0, sticky="ew")

        self.java_alert_actions = ctk.CTkFrame(
            self.env_summary_row, fg_color="transparent"
        )
        self.java_alert_actions.grid(row=0, column=1, sticky="e", padx=(10, 0))
        self.goto_settings_button = make_button(
            self.java_alert_actions,
            "前往设置",
            lambda: owner.show_page("settings"),
            font_family=self._font,
            width=78,
            height=26,
            font_size=11,
        )
        self.goto_settings_button.pack(side="left", padx=(0, 6))
        self.get_java_button = make_button(
            self.java_alert_actions,
            "获取 Java…",
            owner._open_java_manager,
            font_family=self._font,
            width=86,
            height=26,
            font_size=11,
        )
        self.get_java_button.pack(side="left")
        self.java_alert_actions.grid_remove()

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

    def update_env_summary(
        self,
        text: str,
        *,
        color: str | tuple[str, str] = MUTED,
        show_java_actions: bool = False,
    ) -> None:
        """Update the 1-line runtime summary and toggle Java quick actions."""
        self.owner.launch_env_summary_var.set(text)
        self.env_summary_label.configure(text_color=color)
        if show_java_actions:
            self.java_alert_actions.grid()
        else:
            self.java_alert_actions.grid_remove()

    def set_busy(self, busy: bool) -> None:
        self.get_java_button.configure(state="disabled" if busy else "normal")
