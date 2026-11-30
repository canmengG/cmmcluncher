"""CurseForge API key modal dialog."""

from __future__ import annotations

import tkinter as tk
import webbrowser

import customtkinter as ctk

from ..theme import (
    BG,
    MUTED,
    TEXT,
    center_toplevel,
    make_button,
    make_entry,
    make_label,
)


class CurseForgeKeyDialog(ctk.CTkToplevel):
    """Small modal dialog that stores the CurseForge API key locally."""

    def __init__(self, parent: tk.Misc, current: str = "", *, font_family: str = "Microsoft YaHei UI") -> None:
        super().__init__(parent)
        self.result: str | None = None
        self._font = font_family
        self.title("CurseForge API Key")
        self.configure(fg_color=BG)
        self.resizable(False, False)
        self.transient(parent)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=16)

        make_label(
            body,
            "CurseForge 需要 API Key",
            font_family=self._font,
            size=15,
            weight="bold",
            text_color=TEXT,
        ).pack(anchor="w")
        make_label(
            body,
            (
                "在 https://console.curseforge.com/ 申请 Key 后粘贴到这里。\n"
                "Key 只保存在本机 config.json，不会写入日志或发布包。\n"
                "不配置 Key 时仍可正常使用 Modrinth。"
            ),
            font_family=self._font,
            size=12,
            text_color=MUTED,
            justify="left",
        ).pack(anchor="w", pady=(6, 12))

        self.var = tk.StringVar(value=current)
        entry = make_entry(
            body,
            self.var,
            placeholder_text="粘贴 CurseForge API Key（留空保存即清空）",
            show="*",
            font_family="Consolas",
            font_size=12,
        )
        entry.pack(fill="x", pady=(0, 14))
        entry.bind("<Return>", lambda _event: self._save())

        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(fill="x")
        make_button(
            buttons,
            "打开申请页面",
            lambda: webbrowser.open("https://console.curseforge.com/"),
            font_family=self._font,
            width=110,
        ).pack(side="left")
        make_button(
            buttons,
            "保存",
            self._save,
            primary=True,
            font_family=self._font,
            width=84,
        ).pack(side="right")
        make_button(
            buttons,
            "取消",
            self._cancel,
            font_family=self._font,
            width=84,
        ).pack(side="right", padx=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self._cancel)
        center_toplevel(self, parent, 520, 230)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.after(20, lambda: self._focus(entry))

    def _focus(self, entry: ctk.CTkEntry) -> None:
        try:
            if self.winfo_exists():
                self.lift()
                entry.focus_set()
        except tk.TclError:
            pass

    def _save(self) -> None:
        self.result = self.var.get().strip()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
