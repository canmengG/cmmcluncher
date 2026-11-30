"""Microsoft OAuth device-code login dialog."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox

import customtkinter as ctk

from ...core.models import MicrosoftAccount
from ...core.msauth import (
    AuthCancelled,
    AuthError,
    HttpAuthTransport,
    login_device_code,
    validate_client_id,
)
from ..theme import (
    ACCENT,
    BG,
    CARD,
    MUTED,
    TEXT,
    center_toplevel,
    make_button,
    make_card,
    make_entry,
    make_label,
)


class MicrosoftLoginDialog(ctk.CTkToplevel):
    """Device-code login dialog; network work runs off the Tk thread."""

    def __init__(self, owner, initial_client_id: str = "") -> None:
        super().__init__(owner)
        self.owner = owner
        self._font = owner._font_family
        self._closed = False
        self._cancel = threading.Event()
        self._events: queue.Queue[tuple] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._verification_uri = ""
        self.title("微软登录")
        self.configure(fg_color=BG)
        self.transient(owner)
        self.resizable(False, False)
        center_toplevel(self, owner, 650, 520)
        self.client_id_var = tk.StringVar(value=initial_client_id)
        self.status_var = tk.StringVar(value="")
        self.code_var = tk.StringVar(value="")
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.after(20, self._bring_front)
        self.after(120, self._poll)

    def _bring_front(self) -> None:
        try:
            if self.winfo_exists():
                self.lift()
                self.focus_set()
        except tk.TclError:
            pass

    def _build(self) -> None:
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=18)
        body.grid_columnconfigure(0, weight=1)

        make_label(
            body,
            "微软账户登录",
            font_family=self._font,
            size=18,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        make_label(
            body,
            (
                "使用 Microsoft 设备代码登录，浏览器完成验证后会自动返回。\n"
                "启动器不会保存密码；刷新令牌使用 Windows DPAPI 加密保存。"
            ),
            font_family=self._font,
            size=12,
            text_color=MUTED,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(6, 14))

        make_label(
            body,
            "Azure Application (client) ID",
            font_family=self._font,
            size=12,
            weight="bold",
            text_color=TEXT,
        ).grid(row=2, column=0, sticky="w")
        self.client_id_entry = make_entry(
            body,
            self.client_id_var,
            placeholder_text="00000000-0000-0000-0000-000000000000",
            font_family="Consolas",
            font_size=12,
            height=36,
        )
        self.client_id_entry.grid(row=3, column=0, sticky="ew", pady=(5, 4))
        make_label(
            body,
            (
                "在 Entra ID → 应用注册中复制；应用需允许公共客户端流。"
                "只登录个人 Microsoft 账户时，应用类型选“仅个人 Microsoft 账户”。"
            ),
            font_family=self._font,
            size=11,
            text_color=MUTED,
            justify="left",
            wraplength=590,
        ).grid(row=4, column=0, sticky="w", pady=(0, 14))

        self.code_frame = make_card(body, fg_color=CARD)
        self.code_frame.grid(row=5, column=0, sticky="ew", pady=(0, 12))
        self.code_frame.grid_columnconfigure(0, weight=1)
        code_inner = ctk.CTkFrame(self.code_frame, fg_color="transparent")
        code_inner.pack(fill="x", padx=16, pady=12)
        make_label(
            code_inner,
            "在浏览器中输入以下代码",
            font_family=self._font,
            size=11,
            text_color=MUTED,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            code_inner,
            textvariable=self.code_var,
            text_color=ACCENT,
            font=ctk.CTkFont(family="Consolas", size=26, weight="bold"),
        ).grid(row=1, column=0, sticky="w", pady=(2, 8))
        code_buttons = ctk.CTkFrame(code_inner, fg_color="transparent")
        code_buttons.grid(row=2, column=0, sticky="w")
        make_button(
            code_buttons, "复制代码", self._copy_code, font_family=self._font, width=90
        ).pack(side="left")
        make_button(
            code_buttons, "打开浏览器", self._open_browser, font_family=self._font, width=106
        ).pack(side="left", padx=(8, 0))
        self.code_frame.grid_remove()

        self.status_label = make_label(
            body,
            textvariable=self.status_var,
            font_family=self._font,
            size=12,
            text_color=MUTED,
            justify="left",
            wraplength=590,
        )
        self.status_label.grid(row=6, column=0, sticky="w", pady=(0, 12))

        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.grid(row=7, column=0, sticky="ew")
        self.close_button = make_button(
            buttons, "关闭", self._close, font_family=self._font, width=90
        )
        self.close_button.pack(side="right")
        self.start_button = make_button(
            buttons, "开始登录", self._start, primary=True, font_family=self._font, width=106
        )
        self.start_button.pack(side="right", padx=(0, 8))

    def _set_running(self, running: bool) -> None:
        state = "disabled" if running else "normal"
        self.start_button.configure(state=state)
        self.client_id_entry.configure(state=state)
        self.close_button.configure(text="取消" if running else "关闭")

    def _start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        client_id = self.client_id_var.get().strip()
        try:
            validate_client_id(client_id)
        except AuthError as exc:
            messagebox.showerror("client ID 无效", str(exc), parent=self)
            return
        self._cancel.clear()
        self._set_running(True)
        self.status_var.set("正在向 Microsoft 请求设备代码…")
        self.code_frame.grid_remove()
        self._thread = threading.Thread(
            target=self._worker,
            args=(client_id,),
            daemon=True,
            name="msa-login",
        )
        self._thread.start()

    def _worker(self, client_id: str) -> None:
        transport = HttpAuthTransport()
        try:
            account = login_device_code(
                client_id,
                transport,
                on_code=lambda code: self._events.put(("code", code)),
                cancel=self._cancel,
            )
            self._events.put(("done", account, client_id))
        except AuthCancelled:
            self._events.put(("cancelled",))
        except AuthError as exc:
            self._events.put(("error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - keep the dialog responsive
            self._events.put(("error", f"微软登录失败：{exc}"))

    def _poll(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, *payload = self._events.get_nowait()
                if kind == "code":
                    self._show_code(payload[0])
                elif kind == "done":
                    self._done(payload[0], payload[1])
                elif kind == "cancelled":
                    self._close()
                    return
                elif kind == "error":
                    self._error(str(payload[0]))
        except queue.Empty:
            pass
        if not self._closed:
            self.after(120, self._poll)

    def _show_code(self, code) -> None:
        self._verification_uri = code.verification_uri
        self.code_var.set(code.user_code)
        self.code_frame.grid()
        self.status_var.set(
            f"请在浏览器中打开 {code.verification_uri}\n"
            f"输入代码后等待完成；代码约 {max(1, code.expires_in // 60)} 分钟内有效。"
        )
        try:
            webbrowser.open(code.verification_uri)
        except Exception:
            pass

    def _copy_code(self) -> None:
        value = self.code_var.get().strip()
        if value:
            self.clipboard_clear()
            self.clipboard_append(value)
            self.status_var.set("代码已复制到剪贴板。")

    def _open_browser(self) -> None:
        if self._verification_uri:
            try:
                webbrowser.open(self._verification_uri)
            except Exception:
                pass

    def _done(self, account: MicrosoftAccount, client_id: str) -> None:
        self._set_running(False)
        try:
            self.owner._on_ms_login_success(account, client_id)
        except Exception as exc:
            self.status_var.set(f"登录成功，但保存界面状态失败：{exc}")
            return
        self.status_var.set(f"登录成功：{account.name}")
        self.after(400, self._close)

    def _error(self, message: str) -> None:
        self._set_running(False)
        self.status_var.set("登录失败，可检查 client ID 后重试。")
        messagebox.showerror("微软登录失败", message, parent=self)

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._cancel.set()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.owner._ms_dialog = None
        self.destroy()
