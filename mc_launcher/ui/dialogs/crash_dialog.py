"""Modal dialog displaying auto-diagnosed crash findings and redacted bundle export."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ...core.diagnostics import CrashReport, format_crash_report, redact_text
from ...core.errors import LauncherError
from ..theme import (
    ACCENT,
    ACCENT_SOFT,
    BG,
    BLUE,
    BORDER,
    CARD,
    CARD_HOVER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    RED,
    SELECT_BG,
    TEXT,
    YELLOW,
    apply_window_icon,
    center_toplevel,
    configure_textbox_tags,
    make_button,
    make_card,
    make_label,
    resolve_color,
)


class CrashDiagnosticsDialog(ctk.CTkToplevel):
    """Display structured crash analysis, redacted excerpts, and ZIP export."""

    def __init__(self, owner, report: CrashReport, *, on_export=None) -> None:
        super().__init__(owner)
        self.owner = owner
        self.report = report
        self._on_export = on_export
        self._font = owner._font_family

        has_error = report.exit_code not in (None, 0) or any(
            item.severity == "error" for item in report.findings
        )
        title_text = "崩溃诊断报告" if has_error else "运行诊断与日志导出"
        self.title(
            f"{title_text} · {report.version_id}" if report.version_id else title_text
        )
        self.configure(fg_color=BG)
        self.minsize(680, 520)
        self.transient(owner)
        self.grab_set()
        from ..window import resource_path

        apply_window_icon(self, resource_path)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.view_var = tk.StringVar(value="诊断结论")
        self.feedback_var = tk.StringVar(value="")

        self._build_ui(title_text, has_error)
        self._populate_views()
        self._on_view_changed("诊断结论")
        center_toplevel(self, owner, 780, 590)

    def _build_ui(self, title_text: str, has_error: bool) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 8))
        header.grid_columnconfigure(0, weight=1)

        make_label(
            header,
            title_text,
            font_family=self._font,
            size=16,
            weight="bold",
            text_color=RED if has_error else ACCENT,
        ).grid(row=0, column=0, sticky="w")

        meta_parts: list[str] = []
        if self.report.version_id:
            meta_parts.append(f"版本：{self.report.version_id}")
        if self.report.exit_code is not None:
            meta_parts.append(f"退出代码：{self.report.exit_code}")
        meta_parts.append(self.report.summary)
        make_label(
            header,
            "  ·  ".join(meta_parts),
            font_family=self._font,
            size=12,
            text_color=TEXT,
            wraplength=710,
            justify="left",
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(4, 2))

        make_label(
            header,
            "所有导出内容均自动脱敏（移除令牌 / UUID / 用户目录名）",
            font_family=self._font,
            size=11,
            text_color=ACCENT,
        ).grid(row=2, column=0, sticky="w", pady=(2, 0))

        switch_row = ctk.CTkFrame(self, fg_color="transparent")
        switch_row.grid(row=1, column=0, sticky="ew", padx=20, pady=(4, 8))
        self.view_switch = ctk.CTkSegmentedButton(
            switch_row,
            values=["诊断结论", "脱敏日志摘录"],
            variable=self.view_var,
            command=self._on_view_changed,
            height=32,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            selected_color=ACCENT_SOFT,
            selected_hover_color=SELECT_BG,
            unselected_color=CARD,
            unselected_hover_color=CARD_HOVER,
            text_color=TEXT,
            font=ctk.CTkFont(family=self._font, size=12, weight="bold"),
        )
        self.view_switch.pack(side="left")

        body_card = make_card(self)
        body_card.grid(row=2, column=0, sticky="nsew", padx=20)
        body_card.grid_columnconfigure(0, weight=1)
        body_card.grid_rowconfigure(0, weight=1)

        self.summary_text = ctk.CTkTextbox(
            body_card,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT,
            font=ctk.CTkFont(family=self._font, size=12),
            wrap="word",
            state="disabled",
        )
        self.excerpt_text = ctk.CTkTextbox(
            body_card,
            corner_radius=RADIUS_CONTROL,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT,
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
            state="disabled",
        )
        self.summary_text.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        self.excerpt_text.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        self._configure_tags()

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=20, pady=(10, 14))
        footer.grid_columnconfigure(1, weight=1)

        left_btns = ctk.CTkFrame(footer, fg_color="transparent")
        left_btns.grid(row=0, column=0, sticky="w")
        self.copy_button = make_button(
            left_btns,
            "复制诊断报告",
            self._copy_report,
            font_family=self._font,
            width=116,
        )
        self.copy_button.pack(side="left")
        self.export_button = make_button(
            left_btns,
            "导出脱敏诊断包…",
            self._export_bundle,
            font_family=self._font,
            width=140,
        )
        self.export_button.pack(side="left", padx=(8, 0))
        self.open_logs_button = make_button(
            left_btns,
            "打开日志目录",
            self._open_logs_dir,
            font_family=self._font,
            width=112,
            state="normal" if self._resolve_logs_target() is not None else "disabled",
        )
        self.open_logs_button.pack(side="left", padx=(8, 0))

        self.feedback_label = make_label(
            footer,
            textvariable=self.feedback_var,
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
        )
        self.feedback_label.grid(row=0, column=1, sticky="ew", padx=12)

        self.close_button = make_button(
            footer,
            "关闭",
            self._on_close,
            primary=True,
            font_family=self._font,
            width=92,
        )
        self.close_button.grid(row=0, column=2, sticky="e")

    def _configure_tags(self) -> None:
        configure_textbox_tags(self.summary_text)
        configure_textbox_tags(self.excerpt_text)
        inner = getattr(self.summary_text, "_textbox", self.summary_text)
        inner.tag_configure(
            "heading",
            foreground=resolve_color(TEXT),
            font=ctk.CTkFont(family=self._font, size=13, weight="bold"),
        )
        inner.tag_configure("evidence", foreground=resolve_color(BLUE))

    def refresh_theme(self) -> None:
        self._configure_tags()

    def _populate_views(self) -> None:
        inner = getattr(self.summary_text, "_textbox", self.summary_text)
        self.summary_text.configure(state="normal")
        inner.delete("1.0", "end")

        if self.report.suspected_mods:
            inner.insert("end", "疑似涉及模组：", "heading")
            inner.insert("end", "、".join(self.report.suspected_mods) + "\n\n", "warning")

        for idx, finding in enumerate(self.report.findings, start=1):
            sev_tag = finding.severity if finding.severity in ("error", "warning") else "info"
            sev_text = {"error": "严重", "warning": "警告", "info": "提示"}.get(
                finding.severity, finding.severity
            )
            inner.insert("end", f"{idx}. [{sev_text}] {finding.title}\n", sev_tag)
            inner.insert("end", f"   说明：{finding.explanation}\n", "info")
            for s_idx, tip in enumerate(finding.suggestions, start=1):
                inner.insert("end", f"   建议 {s_idx}：{tip}\n", "success")
            if finding.evidence:
                inner.insert("end", "   线索：\n", "muted")
                for line in finding.evidence:
                    inner.insert("end", f"     • {line}\n", "evidence")
            inner.insert("end", "\n", "info")

        available = self.report.artifacts.available_paths()
        if available:
            inner.insert("end", "已发现关联文件：\n", "heading")
            for label, path in available:
                inner.insert("end", f"  - {label}：{redact_text(str(path))}\n", "muted")

        self.summary_text.configure(state="disabled")

        ex_inner = getattr(self.excerpt_text, "_textbox", self.excerpt_text)
        self.excerpt_text.configure(state="normal")
        ex_inner.delete("1.0", "end")
        ex_inner.insert("end", self.report.excerpt or "（暂无可展示的日志摘录）", "info")
        self.excerpt_text.configure(state="disabled")

    def _on_view_changed(self, value: str) -> None:
        self.view_var.set(value)
        if value == "脱敏日志摘录":
            self.summary_text.grid_remove()
            self.excerpt_text.grid()
        else:
            self.excerpt_text.grid_remove()
            self.summary_text.grid()

    def _copy_report(self) -> None:
        text = format_crash_report(self.report)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.feedback_var.set("已复制诊断报告到剪贴板")
        self.feedback_label.configure(text_color=ACCENT)

    def _default_zip_name(self) -> str:
        raw_ver = self.report.version_id or "minecraft"
        safe_ver = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_ver).strip("._") or "minecraft"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return f"mc-diagnostics-{safe_ver}-{stamp}.zip"

    def _export_bundle(self) -> None:
        chosen = filedialog.asksaveasfilename(
            title="导出脱敏诊断包",
            defaultextension=".zip",
            initialfile=self._default_zip_name(),
            filetypes=[("ZIP archive", "*.zip"), ("All files", "*.*")],
            parent=self,
        )
        if not chosen:
            return
        try:
            dest = Path(chosen)
            if self._on_export is not None:
                out_path = self._on_export(self.report, dest)
            elif hasattr(self.owner, "_export_crash_bundle"):
                out_path = self.owner._export_crash_bundle(self.report, dest)
            else:
                raise LauncherError("当前界面未连接诊断包导出处理。")
        except LauncherError as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)
            return
        self.feedback_var.set(f"已导出：{out_path.name}")
        self.feedback_label.configure(text_color=ACCENT)
        messagebox.showinfo(
            "诊断包已导出",
            f"已写入脱敏诊断包：\n{out_path}\n\n"
            "包内内容已移除微软令牌、API Key、玩家名/UUID 与系统用户名。",
            parent=self,
        )

    def _resolve_logs_target(self) -> Path | None:
        game_dir = self.report.game_dir
        if game_dir is not None:
            for candidate in (
                game_dir / "crash-reports",
                game_dir / "logs",
                game_dir,
            ):
                if candidate.is_dir():
                    return candidate
        for path in (
            self.report.artifacts.crash_report,
            self.report.artifacts.latest_log,
            self.report.artifacts.explicit_log,
        ):
            if path is not None and path.parent.is_dir():
                return path.parent
        return None

    def _open_logs_dir(self) -> None:
        target = self._resolve_logs_target()
        if target is None:
            return
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except OSError as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self)

    def _on_close(self) -> None:
        if getattr(self.owner, "_crash_dialog", None) is self:
            self.owner._crash_dialog = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
