"""Launcher cache inventory and selective clean-up dialog."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from ...core.cache import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    clean_cache,
    format_clean_report,
    scan_cache,
    total_cache_bytes,
)
from ...core.net import human_size
from ..theme import (
    BG,
    MUTED,
    SUBTLE,
    TEXT,
    center_toplevel,
    make_button,
    make_checkbox,
    make_label,
    make_treeview,
)


class CacheDialog(ctk.CTkToplevel):
    """Size accounting and selective clean-up of known launcher caches."""

    def __init__(self, owner) -> None:
        super().__init__(owner)
        self.owner = owner
        self._font = owner._font_family
        self._usages = []
        self._vars: dict[str, tk.BooleanVar] = {}
        self.title("缓存清理")
        self.configure(fg_color=BG)
        self.minsize(720, 400)
        self.transient(owner)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self._build()
        self.reload()
        self.protocol("WM_DELETE_WINDOW", self._close)
        center_toplevel(self, owner, 840, 520)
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
            "缓存与临时文件",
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
            "category": ("类别", 240, "w"),
            "files": ("文件数", 100, "center"),
            "size": ("占用", 140, "center"),
        }
        table_box, self.tree, _scroll = make_treeview(
            outer,
            ("category", "files", "size"),
            headings,
            height=6,
            stretch_columns=("category",),
        )
        table_box.grid(row=1, column=0, sticky="nsew")

        checks = ctk.CTkFrame(outer, fg_color="transparent")
        checks.grid(row=2, column=0, sticky="ew", pady=(10, 4))
        for idx, category in enumerate(CATEGORY_ORDER):
            variable = tk.BooleanVar(value=False)
            self._vars[category] = variable
            make_checkbox(
                checks,
                CATEGORY_LABELS[category],
                variable,
                font_family=self._font,
                font_size=12,
            ).grid(row=idx // 3, column=idx % 3, sticky="w", padx=(0, 18), pady=2)

        self.detail_var = tk.StringVar(value="")
        make_label(
            outer,
            textvariable=self.detail_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            justify="left",
            anchor="w",
        ).grid(row=3, column=0, sticky="w", pady=(6, 0))
        make_label(
            outer,
            (
                "只清理启动器元数据缓存、内容图标缩略图、已下载的 Forge 安装器、"
                "临时 natives 和游戏目录内未完成的 *.part 分片。\n"
                "不会删除 versions、libraries、assets、resources、存档或配置。"
            ),
            font_family=self._font,
            size=11,
            text_color=SUBTLE,
            justify="left",
            anchor="w",
        ).grid(row=4, column=0, sticky="w", pady=(3, 12))

        buttons = ctk.CTkFrame(outer, fg_color="transparent")
        buttons.grid(row=5, column=0, sticky="ew")
        make_button(
            buttons, "清理选中", self._clean_selected, font_family=self._font, width=96
        ).pack(side="left")
        make_button(
            buttons, "全部清理", self._clean_all, danger=True, font_family=self._font, width=96
        ).pack(side="left", padx=(8, 0))
        make_button(
            buttons, "重新统计", self.reload, font_family=self._font, width=92
        ).pack(side="left", padx=(8, 0))
        make_button(
            buttons, "关闭", self._close, primary=True, font_family=self._font, width=84
        ).pack(side="right")

    def refresh_theme(self) -> None:
        self.tree.update_idletasks()

    def reload(self) -> None:
        self._usages = scan_cache(self.owner.root_info)
        self.tree.delete(*self.tree.get_children())
        for usage in self._usages:
            self.tree.insert(
                "",
                "end",
                iid=usage.category,
                values=(
                    usage.label,
                    usage.files,
                    human_size(usage.bytes),
                ),
            )
        self.hint_var.set(
            f"合计 {human_size(total_cache_bytes(self._usages))}"
            + (
                ""
                if self.owner.root_info is not None
                else "（未选择游戏目录，未统计 *.part）"
            )
        )
        self.detail_var.set(
            "\n".join(
                f"{usage.label}：{usage.description}" for usage in self._usages
            )
        )

    def _chosen(self, all_: bool) -> list[str]:
        if all_:
            return list(CATEGORY_ORDER)
        return [category for category, variable in self._vars.items() if variable.get()]

    def _clean_selected(self) -> None:
        self._clean(self._chosen(False), "清理选中缓存")

    def _clean_all(self) -> None:
        self._clean(self._chosen(True), "清理全部缓存")

    def _clean(self, categories: list[str], title: str) -> None:
        if not categories:
            messagebox.showwarning(
                "未选择类别", "请先勾选要清理的缓存类别。", parent=self
            )
            return
        labels = "、".join(CATEGORY_LABELS[item] for item in categories)
        estimate = sum(
            usage.bytes
            for usage in self._usages
            if usage.category in categories
        )
        proceed = messagebox.askyesno(
            title,
            f"将清理：{labels}\n预计释放约 {human_size(estimate)}。\n\n"
            "只删除启动器缓存、Forge 安装器、临时 natives 和未完成的 *.part "
            "分片；\n不会删除 versions、libraries、assets、resources、存档或配置。\n\n"
            "确定继续？",
            parent=self,
        )
        if not proceed:
            return
        report = clean_cache(
            categories,
            self.owner.root_info,
            logger=lambda message: self.owner._append_log(message, "muted"),
        )
        text = format_clean_report(report)
        self.owner._append_log(text, "success" if report.ok else "warning")
        if report.ok:
            messagebox.showinfo("清理完成", text, parent=self)
        else:
            messagebox.showwarning("部分清理失败", text, parent=self)
        self.reload()

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.owner._cache_dialog = None
        self.destroy()
