"""Download / install page: game versions, loaders, integrity check, and queue."""

from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from ...core.manifest import KIND_LABELS
from ...core.mirrors import source_labels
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
    make_progressbar,
    make_treeview,
    resolve_color,
)


class DownloadPage(ctk.CTkFrame):
    """Remote Minecraft + loader downloader and file integrity verifier."""

    def __init__(self, master: tk.Misc, owner) -> None:
        super().__init__(master, fg_color="transparent")
        self.owner = owner
        self._font = owner._font_family
        self._build()

    def _build(self) -> None:
        owner = self.owner
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Top filters card
        top = make_card(self)
        top.grid(row=0, column=0, sticky="ew")
        body = ctk.CTkFrame(top, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=10)
        for column, weight in ((1, 3), (3, 2), (5, 2)):
            body.grid_columnconfigure(column, weight=weight)

        make_label(body, "游戏目录", font_family=self._font, size=12).grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=3
        )
        owner.dl_dir_entry = make_entry(
            body, owner.game_dir_var, font_family=self._font
        )
        owner.dl_dir_entry.grid(row=0, column=1, columnspan=4, sticky="ew", pady=3)
        owner.dl_dir_entry.bind("<Return>", lambda _e: owner._dl_set_root())
        owner.dl_browse_button = make_button(
            body, "浏览…", owner._dl_browse_dir, font_family=self._font, width=88
        )
        owner.dl_browse_button.grid(row=0, column=5, sticky="e", padx=(8, 0), pady=3)

        make_label(body, "下载源", font_family=self._font, size=12).grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=3
        )
        owner.dl_source_combo = make_combo(
            body,
            owner.dl_source_var,
            [label for _id, label in source_labels()],
            command=lambda _v: owner._dl_on_source_change(),
            font_family=self._font,
        )
        owner.dl_source_combo.grid(row=1, column=1, sticky="ew", pady=3)
        owner.dl_source_hint_label = make_label(
            body,
            textvariable=owner.dl_source_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
        )
        owner.dl_source_hint_label.grid(
            row=1, column=2, columnspan=4, sticky="w", padx=(10, 0)
        )

        make_label(body, "版本类型", font_family=self._font, size=12).grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=3
        )
        kind_row = ctk.CTkFrame(body, fg_color="transparent")
        kind_row.grid(row=2, column=1, columnspan=5, sticky="ew", pady=3)
        owner.dl_kind_combo = make_combo(
            kind_row,
            owner.dl_kind_var,
            list(KIND_LABELS.values()),
            command=lambda _v: owner._dl_refresh_tree(),
            width=120,
            font_family=self._font,
        )
        owner.dl_kind_combo.pack(side="left")
        owner.dl_filter_entry = make_entry(
            kind_row,
            owner.dl_filter_var,
            placeholder_text="搜索版本号（如 1.20.1）",
            font_family=self._font,
        )
        owner.dl_filter_entry.pack(side="left", fill="x", expand=True, padx=(10, 10))
        owner.dl_filter_entry.bind("<KeyRelease>", lambda _e: owner._dl_refresh_tree())
        owner.dl_refresh_button = make_button(
            kind_row, "刷新远程列表", owner._dl_load_remote, font_family=self._font, width=116
        )
        owner.dl_refresh_button.pack(side="right")

        make_label(
            body,
            "仅 HTTPS · 主机允许列表 · SHA-1 校验 · 失败自动回退官方源",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=3, column=1, columnspan=5, sticky="w", pady=(2, 0))

        # Middle remote version list card
        tree_card = make_card(self)
        tree_card.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        tree_card.grid_rowconfigure(1, weight=1)
        tree_card.grid_columnconfigure(0, weight=1)

        tree_header = ctk.CTkFrame(tree_card, fg_color="transparent")
        tree_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))
        tree_header.grid_columnconfigure(1, weight=1)
        make_label(
            tree_header,
            "可选版本",
            font_family=self._font,
            size=13,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        make_label(
            tree_header,
            textvariable=owner.dl_version_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=0, column=1, sticky="e")

        headings = {
            "version": ("版本", 280, "w"),
            "type": ("类型", 100, "center"),
            "date": ("发布日期", 120, "center"),
            "state": ("本地状态", 110, "center"),
        }
        tree_box, owner.dl_tree, _scroll = make_treeview(
            tree_card,
            ("version", "type", "date", "state"),
            headings,
            height=6,
            stretch_columns=("version",),
        )
        tree_box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 12))
        owner.dl_tree.bind("<<TreeviewSelect>>", owner._dl_on_version_select)
        self.refresh_theme()

        # Loader & performance options card
        options = make_card(self)
        options.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        options_body = ctk.CTkFrame(options, fg_color="transparent")
        options_body.pack(fill="x", padx=16, pady=10)
        options_body.grid_columnconfigure(1, weight=1)
        options_body.grid_columnconfigure(3, weight=1)
        options_body.grid_columnconfigure(5, weight=2)

        make_label(options_body, "加载器", font_family=self._font, size=12).grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        owner.dl_loader_combo = make_combo(
            options_body,
            owner.dl_loader_var,
            ["原版（Vanilla）", "Fabric", "Forge", "NeoForge", "Quilt"],
            command=lambda _v: owner._dl_on_loader_change(),
            width=155,
            font_family=self._font,
        )
        owner.dl_loader_combo.grid(row=0, column=1, sticky="ew", padx=(0, 14))

        make_label(options_body, "通道", font_family=self._font, size=12).grid(
            row=0, column=2, sticky="w", padx=(0, 8)
        )
        owner.dl_channel_combo = make_combo(
            options_body,
            owner.dl_channel_var,
            ["稳定 / 推荐", "最新 / 实验", "全部"],
            command=lambda _v: owner._dl_on_channel_change(),
            width=125,
            state="disabled",
            font_family=self._font,
        )
        owner.dl_channel_combo.grid(row=0, column=3, sticky="ew", padx=(0, 14))

        make_label(options_body, "加载器版本", font_family=self._font, size=12).grid(
            row=0, column=4, sticky="w", padx=(0, 8)
        )
        owner.dl_loader_version_combo = make_combo(
            options_body,
            owner.dl_loader_version_var,
            [""],
            command=lambda _v: owner._dl_update_expected(),
            state="disabled",
            font_family=self._font,
        )
        owner.dl_loader_version_combo.grid(row=0, column=5, sticky="ew")

        owner.dl_loader_hint_label = make_label(
            options_body,
            textvariable=owner.dl_loader_hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
        )
        owner.dl_loader_hint_label.grid(
            row=1, column=0, columnspan=5, sticky="w", pady=(6, 0)
        )
        owner.dl_deep_check = make_checkbox(
            options_body,
            "深度校验（SHA-1）",
            owner.deep_verify_var,
            font_family=self._font,
            font_size=12,
        )
        owner.dl_deep_check.grid(row=1, column=5, sticky="e", pady=(6, 0))

        perf_row = ctk.CTkFrame(options_body, fg_color="transparent")
        perf_row.grid(row=2, column=0, columnspan=6, sticky="ew", pady=(8, 0))
        make_label(perf_row, "文件并发", font_family=self._font, size=12).pack(side="left")
        owner.threads_spin = IntStepper(
            perf_row,
            owner.threads_var,
            from_=1,
            to=12,
            entry_width=44,
            font_family=self._font,
        )
        owner.threads_spin.pack(side="left", padx=(6, 12))
        make_label(perf_row, "大文件分段", font_family=self._font, size=12).pack(side="left")
        owner.segments_spin = IntStepper(
            perf_row,
            owner.segments_var,
            from_=0,
            to=8,
            entry_width=44,
            font_family=self._font,
        )
        owner.segments_spin.pack(side="left", padx=(6, 8))
        owner.cache_button = make_button(
            perf_row, "缓存清理…", owner._open_cache_dialog, font_family=self._font, width=92
        )
        owner.cache_button.pack(side="right")
        owner.queue_button = make_button(
            perf_row, "下载队列…", owner._open_queue_dialog, font_family=self._font, width=96
        )
        owner.queue_button.pack(side="right", padx=(0, 8))
        owner.enqueue_button = make_button(
            perf_row, "加入队列", owner._dl_enqueue_install, font_family=self._font, width=88
        )
        owner.enqueue_button.pack(side="right", padx=(0, 8))
        make_label(
            perf_row,
            "≥8 MB 启用分段（0/1 关闭）",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).pack(side="left")

        # Bottom action bar + progress
        action_card = make_card(self)
        action_card.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        actions = ctk.CTkFrame(action_card, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=10)
        actions.grid_columnconfigure(0, weight=1)

        owner.dl_status_label = make_label(
            actions,
            textvariable=owner.dl_status_var,
            font_family=self._font,
            size=12,
            text_color=MUTED,
            anchor="w",
        )
        owner.dl_status_label.grid(row=0, column=0, sticky="ew")
        owner.dl_pause_button = make_button(
            actions, "暂停", owner._dl_toggle_pause, font_family=self._font, width=74
        )
        owner.dl_pause_button.grid(row=0, column=1, sticky="e", padx=(8, 0))
        owner.dl_pause_button.configure(state="disabled")
        owner.dl_cancel_button = make_button(
            actions, "取消", owner._dl_cancel_operation, font_family=self._font, width=74
        )
        owner.dl_cancel_button.grid(row=0, column=2, sticky="e", padx=(8, 0))
        owner.dl_cancel_button.configure(state="disabled")
        owner.dl_verify_button = make_button(
            actions, "检查完整性", owner._dl_verify, font_family=self._font, width=102
        )
        owner.dl_verify_button.grid(row=0, column=3, sticky="e", padx=(8, 0))
        owner.dl_install_button = make_button(
            actions,
            "下载 / 补全",
            owner._dl_install,
            primary=True,
            font_family=self._font,
            width=120,
        )
        owner.dl_install_button.grid(row=0, column=4, sticky="e", padx=(8, 0))

        owner.dl_progress = make_progressbar(actions, height=8)
        owner.dl_progress.grid(row=1, column=0, columnspan=5, sticky="ew", pady=(10, 0))

    def refresh_theme(self) -> None:
        self.owner.dl_tree.tag_configure("installed", foreground=resolve_color(ACCENT))
        self.owner.dl_tree.tag_configure("notinstalled", foreground=resolve_color(MUTED))
