"""Local version inventory and safe folder deletion dialog."""

from __future__ import annotations

import os
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from ...core.errors import LauncherError
from ...core.net import human_size
from ...core.version_admin import VersionDetails, list_version_details, remove_version
from ..theme import (
    ACCENT,
    BG,
    MUTED,
    SUBTLE,
    TEXT,
    center_toplevel,
    make_button,
    make_label,
    make_treeview,
    resolve_color,
)


class VersionManagerDialog(ctk.CTkToplevel):
    """Local version inventory plus deletion of a single versions/<folder>."""

    def __init__(self, owner) -> None:
        super().__init__(owner)
        self.owner = owner
        self._font = owner._font_family
        self._details: list[VersionDetails] = []
        self.title("版本管理")
        self.configure(fg_color=BG)
        self.minsize(760, 420)
        self.transient(owner)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self._build()
        self.reload()
        self.protocol("WM_DELETE_WINDOW", self._close)
        center_toplevel(self, owner, 920, 540)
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
        outer.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(outer, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        header.grid_columnconfigure(1, weight=1)
        make_label(
            header,
            "版本管理",
            font_family=self._font,
            size=16,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        self.hint_var = tk.StringVar(value="")
        make_label(
            header,
            textvariable=self.hint_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=0, column=1, sticky="e")

        headings = {
            "version": ("版本目录", 300, "w"),
            "type": ("类型", 80, "center"),
            "loader": ("加载器", 95, "center"),
            "size": ("占用", 90, "center"),
            "modified": ("修改时间", 140, "center"),
            "isolated": ("隔离", 55, "center"),
            "files": ("文件数", 70, "center"),
        }
        table_box, self.tree, _scroll = make_treeview(
            outer,
            ("version", "type", "loader", "size", "modified", "isolated", "files"),
            headings,
            height=10,
            stretch_columns=("version",),
        )
        table_box.grid(row=1, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._update_footer())
        self.tree.bind("<Double-1>", lambda _event: self._open_folder())
        self.refresh_theme()

        self.footer_var = tk.StringVar(value="")
        make_label(
            outer,
            textvariable=self.footer_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
        ).grid(row=2, column=0, sticky="w", pady=(10, 0))
        make_label(
            outer,
            (
                "删除只移除 versions/<版本> 文件夹；共享的 libraries、assets、"
                "resources 与其他版本不受影响。\n"
                "该版本文件夹内的隔离存档和配置会一并删除，删除前请确认。"
            ),
            font_family=self._font,
            size=11,
            text_color=SUBTLE,
            justify="left",
            anchor="w",
        ).grid(row=3, column=0, sticky="w", pady=(3, 10))

        buttons = ctk.CTkFrame(outer, fg_color="transparent")
        buttons.grid(row=4, column=0, sticky="ew")
        self.delete_button = make_button(
            buttons, "删除版本", self._delete, danger=True, font_family=self._font, width=96
        )
        self.delete_button.pack(side="left")
        self.open_button = make_button(
            buttons, "打开版本文件夹", self._open_folder, font_family=self._font, width=124
        )
        self.open_button.pack(side="left", padx=(8, 0))
        make_button(
            buttons, "刷新", self.reload, font_family=self._font, width=76
        ).pack(side="left", padx=(8, 0))
        make_button(
            buttons, "关闭", self._close, primary=True, font_family=self._font, width=84
        ).pack(side="right")

    def refresh_theme(self) -> None:
        self.tree.tag_configure("isolated", foreground=resolve_color(ACCENT))

    def reload(self) -> None:
        owner = self.owner
        if owner.root_info is None:
            self.hint_var.set("未选择游戏目录")
            return
        try:
            self._details = list_version_details(owner.root_info)
        except LauncherError as exc:
            messagebox.showerror("读取版本失败", str(exc), parent=self)
            return
        self.tree.delete(*self.tree.get_children())
        for item in self._details:
            self.tree.insert(
                "",
                "end",
                iid=item.folder_name,
                values=(
                    item.folder_name,
                    item.summary.version_type or "-",
                    item.loader,
                    human_size(item.size_bytes),
                    item.modified_text,
                    item.isolation_text,
                    item.file_count,
                ),
                tags=("isolated",) if item.isolated else (),
            )
        total = sum(item.size_bytes for item in self._details)
        self.hint_var.set(
            f"{len(self._details)} 个版本 · 合计 {human_size(total)} · "
            f"目录 {owner.root_info.versions_dir}"
        )
        if self._details:
            first = self._details[0].folder_name
            self.tree.selection_set(first)
            self.tree.focus(first)
            self.tree.see(first)
        self.delete_button.configure(state="normal" if self._details else "disabled")
        self.open_button.configure(state="normal" if self._details else "disabled")
        self._update_footer()

    def _selected(self) -> VersionDetails | None:
        selection = self.tree.selection()
        if not selection:
            return None
        return next(
            (item for item in self._details if item.folder_name == selection[0]),
            None,
        )

    def _update_footer(self) -> None:
        item = self._selected()
        if item is None:
            self.footer_var.set("请选择一个版本查看详情。")
            return
        inherited = f" · 继承自 {item.inherits_from}" if item.inherits_from else ""
        self.footer_var.set(
            f"{item.summary.folder} · {item.summary.version_type or '未知类型'} · "
            f"加载器 {item.loader} · {item.file_count} 个文件{inherited}"
        )

    def _delete(self) -> None:
        item = self._selected()
        if item is None:
            messagebox.showwarning("未选择版本", "请先在列表中选择一个版本。", parent=self)
            return
        owner = self.owner
        if owner.root_info is None:
            return
        protected: list[Path] = []
        if owner.process is not None and owner.selected_version is not None:
            protected.append(owner.selected_version.folder)
        running = bool(
            owner.process is not None
            and owner.selected_version is not None
            and owner.selected_version.folder.name == item.folder_name
        )
        children = [
            detail.folder_name
            for detail in self._details
            if detail.folder_name != item.folder_name
            and detail.inherits_from in (item.version_id, item.folder_name)
        ]
        child_note = ""
        if children:
            child_note = (
                "\n\n注意：以下版本继承自它，删除后可能无法启动：\n  "
                + "、".join(children[:6])
            )
        proceed = messagebox.askyesno(
            "删除版本",
            f"确定删除版本 {item.folder_name}？\n\n"
            f"类型：{item.summary.version_type or '未知'} · 加载器：{item.loader}\n"
            f"将释放约 {human_size(item.size_bytes)}（{item.file_count} 个文件）。\n\n"
            "只删除 versions/<版本> 文件夹；共享的 libraries、assets、resources "
            "和其他版本不受影响。\n"
            "该文件夹内的隔离存档和配置会一并删除。"
            + child_note,
            parent=self,
        )
        if not proceed:
            return
        if running:
            messagebox.showwarning(
                "版本正在运行",
                "该版本的游戏进程仍在运行，请先关闭游戏再删除。",
                parent=self,
            )
            return
        try:
            result = remove_version(
                owner.root_info, item.folder_name, protected_folders=protected
            )
        except LauncherError as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)
            return
        owner._append_log(
            f"已删除版本 {result.folder_name}，释放 {human_size(result.freed_bytes)}。",
            "success",
        )
        messagebox.showinfo(
            "已删除",
            f"已删除 versions/{result.folder_name}，"
            f"释放 {human_size(result.freed_bytes)}。",
            parent=self,
        )
        if len(self._details) <= 1:
            self._close()
        else:
            self.reload()
        owner._refresh_versions()

    def _open_folder(self) -> None:
        item = self._selected()
        if item is None:
            return
        folder = item.summary.folder
        try:
            if os.name == "nt":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError as exc:
            messagebox.showerror("无法打开文件夹", f"{folder}\n{exc}", parent=self)

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.owner._version_dialog = None
        self.destroy()
