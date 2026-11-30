"""Read-only list of official/vendor Java download pages."""

from __future__ import annotations

import tkinter as tk
import webbrowser
from tkinter import messagebox

import customtkinter as ctk

from ..theme import (
    BG,
    MUTED,
    TEXT,
    center_toplevel,
    make_button,
    make_label,
    make_treeview,
)


class JavaLinksDialog(ctk.CTkToplevel):
    """Read-only list of official/vendor Java download pages."""

    def __init__(self, parent: tk.Misc, app, links) -> None:
        super().__init__(parent)
        self.app = app
        self._font = app._font_family
        self._links = list(links)
        self.title("手动下载 Java 的网址")
        self.configure(fg_color=BG)
        self.minsize(760, 420)
        self.transient(parent)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        center_toplevel(self, app, 940, 540)
        self.after(20, self._bring_front)

    def _bring_front(self) -> None:
        try:
            if self.winfo_exists():
                self.lift()
                self.focus_set()
        except tk.TclError:
            pass

    def _build(self) -> None:
        outer = ctk.CTkFrame(self, fg_color="transparent")
        outer.pack(fill="both", expand=True, padx=18, pady=14)
        outer.grid_columnconfigure(0, weight=1)
        outer.grid_rowconfigure(2, weight=1)

        make_label(
            outer,
            "自行下载 Java（不经过启动器）",
            font_family=self._font,
            size=16,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        make_label(
            outer,
            (
                "推荐下载 Windows x64 的 JDK/JRE zip，解压后回到 Java 管理点击"
                "“导入已有 Java…”选择 bin\\java.exe。\n"
                "Mojang 清单适合核对组件或脚本下载；启动器的 Java 下载也只使用 Mojang 官方文件。"
            ),
            font_family=self._font,
            size=11,
            text_color=MUTED,
            justify="left",
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(4, 10))

        headings = {
            "label": ("来源 / 说明", 300, "w"),
            "url": ("网址", 580, "w"),
        }
        table_box, self.tree, _scroll = make_treeview(
            outer,
            ("label", "url"),
            headings,
            height=10,
            stretch_columns=("url",),
            horizontal_scroll=True,
        )
        table_box.grid(row=2, column=0, sticky="nsew")
        for index, link in enumerate(self._links):
            self.tree.insert("", "end", iid=str(index), values=(link.label, link.url))
        self.tree.bind("<Double-1>", lambda _event: self._open())

        self.note_var = tk.StringVar(value="选择一行后打开或复制；双击可直接打开。")
        make_label(
            outer,
            textvariable=self.note_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            justify="left",
            anchor="w",
        ).grid(row=3, column=0, sticky="w", pady=(8, 10))

        buttons = ctk.CTkFrame(outer, fg_color="transparent")
        buttons.grid(row=4, column=0, sticky="ew")
        make_button(
            buttons, "打开链接", self._open, font_family=self._font, width=96
        ).pack(side="left")
        make_button(
            buttons, "复制网址", self._copy, font_family=self._font, width=96
        ).pack(side="left", padx=(8, 0))
        make_button(
            buttons, "复制全部", self._copy_all, font_family=self._font, width=96
        ).pack(side="left", padx=(8, 0))
        make_button(
            buttons, "关闭", self._close, primary=True, font_family=self._font, width=84
        ).pack(side="right")

    def _selected(self) -> int | None:
        selection = self.tree.selection()
        if not selection:
            return None
        try:
            return int(selection[0])
        except (TypeError, ValueError):
            return None

    def _open(self) -> None:
        index = self._selected()
        if index is None:
            self.note_var.set("请先选择一行。")
            return
        link = self._links[index]
        try:
            webbrowser.open(link.url)
            self.note_var.set(f"已在浏览器中打开：{link.url}")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                "无法打开浏览器",
                f"{link.url}\n\n{exc}\n\n可以点击“复制网址”手动粘贴到浏览器。",
                parent=self,
            )

    def _copy(self) -> None:
        index = self._selected()
        if index is None:
            self.note_var.set("请先选择一行。")
            return
        link = self._links[index]
        self.clipboard_clear()
        self.clipboard_append(link.url)
        self.note_var.set(f"已复制：{link.url}")
        if link.note:
            self.note_var.set(f"已复制：{link.url}\n{link.note}")

    def _copy_all(self) -> None:
        text = "\n".join(f"{link.label}\n{link.url}" for link in self._links)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.note_var.set(f"已复制 {len(self._links)} 个网址。")

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
