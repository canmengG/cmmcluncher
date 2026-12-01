"""Read-only release update notification dialog."""

from __future__ import annotations

import tkinter as tk
import webbrowser

import customtkinter as ctk

from ... import APP_VERSION
from ...core.settings import (
    auto_check_updates_enabled,
    ignored_update_version,
    set_auto_check_updates,
    set_ignored_update_version,
)
from ...core.updates import (
    RELEASES_PAGE_URL,
    UpdateCheckResult,
    is_newer_version,
    validate_release_url,
)
from ..theme import (
    ACCENT,
    ACCENT_SOFT,
    ACCENT_TEXT,
    BG,
    BLUE,
    BORDER,
    CARD,
    CARD_HOVER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    RED,
    TEXT,
    YELLOW,
    apply_window_icon,
    center_toplevel,
    configure_textbox_tags,
    make_button,
    make_card,
    make_checkbox,
    make_label,
    resource_path,
)


class UpdateDialog(ctk.CTkToplevel):
    """Display latest GitHub Release notes and open the release page safely."""

    def __init__(self, owner, result: UpdateCheckResult | None = None) -> None:
        super().__init__(owner)
        self.owner = owner
        self._font = owner._font_family
        self._result = result

        self.title("检查更新")
        self.configure(fg_color=BG)
        self.minsize(600, 440)
        self.transient(owner)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        apply_window_icon(self, resource_path)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.status_var = tk.StringVar(value="正在检查更新…")
        self.meta_var = tk.StringVar(value=f"当前版本：{APP_VERSION}")
        self.auto_check_var = tk.BooleanVar(value=auto_check_updates_enabled())

        self._build_ui()
        self.apply_result(result)
        center_toplevel(self, owner, 680, 500)
        self.after(20, self._bring_front)

    def _bring_front(self) -> None:
        try:
            if self.winfo_exists():
                self.lift()
                self.focus_set()
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 8))
        header.grid_columnconfigure(0, weight=1)

        make_label(
            header,
            "启动器版本更新（只读检查）",
            font_family=self._font,
            size=16,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        self.status_badge = make_label(
            header,
            textvariable=self.status_var,
            font_family=self._font,
            size=12,
            weight="bold",
            text_color=BLUE,
        )
        self.status_badge.grid(row=0, column=1, sticky="e")

        meta_card = make_card(self)
        meta_card.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 10))
        meta_card.grid_columnconfigure(0, weight=1)
        make_label(
            meta_card,
            textvariable=self.meta_var,
            font_family=self._font,
            size=12,
            text_color=TEXT,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
        make_label(
            meta_card,
            "仅通过 api.github.com 只读查询最新发布，不会自动下载或覆盖本地文件。",
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        self.notes_text = ctk.CTkTextbox(
            self,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=BORDER,
            fg_color=INPUT,
            text_color=TEXT,
            font=ctk.CTkFont(family=self._font, size=12),
            wrap="word",
        )
        self.notes_text.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 10))
        configure_textbox_tags(self.notes_text)
        self.notes_text.configure(state="disabled")

        options_row = ctk.CTkFrame(self, fg_color="transparent")
        options_row.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 8))
        self.auto_check_box = make_checkbox(
            options_row,
            "启动时自动检查更新（每 24 小时）",
            self.auto_check_var,
            command=self._on_auto_check_toggled,
            font_family=self._font,
            font_size=12,
        )
        self.auto_check_box.pack(side="left")

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=4, column=0, sticky="ew", padx=20, pady=(4, 16))

        self.recheck_button = make_button(
            footer,
            "重新检查",
            self._recheck,
            font_family=self._font,
            width=96,
            height=34,
        )
        self.recheck_button.pack(side="left", padx=(0, 8))

        self.ignore_button = make_button(
            footer,
            "跳过此版本",
            self._skip_version,
            font_family=self._font,
            width=104,
            height=34,
        )
        self.ignore_button.pack(side="left", padx=(0, 8))

        self.close_button = make_button(
            footer,
            "关闭",
            self._on_close,
            font_family=self._font,
            width=76,
            height=34,
        )
        self.close_button.pack(side="right")

        self.open_page_button = make_button(
            footer,
            "打开发布页",
            self._open_release_page,
            font_family=self._font,
            width=116,
            height=34,
            fg_color=ACCENT,
            hover_color=ACCENT_SOFT,
            text_color=ACCENT_TEXT,
        )
        self.open_page_button.pack(side="right", padx=(0, 8))

    def set_checking(self, checking: bool) -> None:
        if checking:
            self.status_var.set("正在检查更新…")
            self.status_badge.configure(text_color=BLUE)
            self.recheck_button.configure(state="disabled")
        else:
            self.recheck_button.configure(state="normal")

    def apply_result(self, result: UpdateCheckResult | None) -> None:
        self._result = result
        self.recheck_button.configure(state="normal")
        if result is None:
            self.status_var.set("尚未检查")
            self.status_badge.configure(text_color=MUTED)
            self.meta_var.set(f"当前版本：{APP_VERSION}    |    最新发布：待检查")
            self._set_notes("点击“重新检查”查询 GitHub Releases 最新正式版本。")
            self._set_ignore_visible(False)
            return

        if result.error:
            self.status_var.set("检查未完成")
            self.status_badge.configure(text_color=RED)
            self.meta_var.set(f"当前版本：{result.current_version}    |    {result.error}")
            self._set_notes(
                f"{result.error}\n\n你也可以点击“打开发布页”直接在浏览器查看：\n{RELEASES_PAGE_URL}"
            )
            self._set_ignore_visible(False)
            return

        latest = result.latest
        if latest is None:
            self.status_var.set("暂无正式发布")
            self.status_badge.configure(text_color=MUTED)
            self.meta_var.set(f"当前版本：{result.current_version}    |    暂无正式发布版本")
            self._set_notes("当前仓库尚无已发布的正式 Release。")
            self._set_ignore_visible(False)
            return

        cache_note = "（24h 缓存）" if result.from_cache else "（在线查询）"
        date_text = latest.published_at[:10] if latest.published_at else "未知日期"
        self.meta_var.set(
            f"当前版本：{result.current_version}    |    "
            f"最新版本：{latest.version} ({latest.tag_name}) · {date_text} {cache_note}"
        )
        newer = is_newer_version(result.current_version, latest.version)
        if result.has_update:
            self.status_var.set(f"发现新版本 v{latest.version}")
            self.status_badge.configure(text_color=ACCENT)
            self._set_ignore_visible(True)
        elif result.ignored and newer:
            self.status_var.set(f"已跳过 v{latest.version}")
            self.status_badge.configure(text_color=YELLOW)
            self._set_ignore_visible(False)
        else:
            self.status_var.set("已是最新版本")
            self.status_badge.configure(text_color=ACCENT)
            self._set_ignore_visible(False)

        notes = latest.body.strip() or f"{latest.name}\n\n（该版本未填写详细更新说明）"
        self._set_notes(notes)

    def _set_ignore_visible(self, visible: bool) -> None:
        if visible:
            self.ignore_button.configure(state="normal")
            if not self.ignore_button.winfo_manager():
                self.ignore_button.pack(side="left", padx=(0, 8))
        else:
            self.ignore_button.pack_forget()

    def _set_notes(self, text: str) -> None:
        inner = getattr(self.notes_text, "_textbox", self.notes_text)
        self.notes_text.configure(state="normal")
        inner.delete("1.0", "end")
        inner.insert("end", text, "info")
        self.notes_text.configure(state="disabled")

    def _on_auto_check_toggled(self) -> None:
        enabled = bool(self.auto_check_var.get())
        set_auto_check_updates(enabled)
        if hasattr(self.owner, "_config"):
            self.owner._config["auto_check_updates"] = enabled
        if hasattr(self.owner, "_append_log"):
            state_label = "开启" if enabled else "关闭"
            self.owner._append_log(f"已{state_label}启动时自动检查更新（24h）。", "muted")

    def _recheck(self) -> None:
        self.set_checking(True)
        if hasattr(self.owner, "_start_update_check"):
            self.owner._start_update_check(manual=True)

    def _skip_version(self) -> None:
        if self._result is None or self._result.latest is None:
            return
        version = self._result.latest.version
        set_ignored_update_version(version)
        if hasattr(self.owner, "_config"):
            self.owner._config["ignored_update_version"] = version
        updated = UpdateCheckResult(
            current_version=self._result.current_version,
            latest=self._result.latest,
            has_update=False,
            ignored=(ignored_update_version() == version),
            from_cache=self._result.from_cache,
            checked_at=self._result.checked_at,
            error=self._result.error,
        )
        self.apply_result(updated)
        if hasattr(self.owner, "_on_update_result_updated"):
            self.owner._on_update_result_updated(updated)
        if hasattr(self.owner, "_append_log"):
            self.owner._append_log(f"已跳过版本 v{version} 的更新提醒。", "muted")

    def _open_release_page(self) -> None:
        raw_url = (
            self._result.latest.html_url
            if self._result is not None and self._result.latest is not None
            else RELEASES_PAGE_URL
        )
        safe_url = validate_release_url(raw_url)
        webbrowser.open(safe_url)

    def refresh_theme(self) -> None:
        configure_textbox_tags(self.notes_text)
        self.configure(fg_color=BG)
        self.notes_text.configure(fg_color=INPUT, border_color=BORDER, text_color=TEXT)
        self.recheck_button.configure(fg_color=CARD, hover_color=CARD_HOVER, text_color=TEXT)

    def _on_close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        if hasattr(self.owner, "_update_dialog"):
            self.owner._update_dialog = None
        self.destroy()
