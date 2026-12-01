"""Theme tokens, dual-mode palette, and reusable CustomTkinter helpers."""

from __future__ import annotations

import sys
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import ttk
from typing import Callable

import customtkinter as ctk

APPEARANCE_MODES = ("dark", "light", "system")
APPEARANCE_LABELS = {
    "dark": "深色",
    "light": "浅色",
    "system": "系统",
}
LABEL_TO_APPEARANCE = {label: key for key, label in APPEARANCE_LABELS.items()}

# Dual-mode (light, dark) semantic palette
BG = ("#f4f6f9", "#0b0d10")
SIDEBAR = ("#eaeef4", "#10141b")
CARD = ("#ffffff", "#151920")
CARD_ALT = ("#edf1f7", "#1c222d")
CARD_HOVER = ("#e1e7f0", "#26303d")
INPUT = ("#f8fafc", "#0d1117")
BORDER = ("#d4dce7", "#293241")
TEXT = ("#161b22", "#e6edf3")
MUTED = ("#57606a", "#8b949e")
SUBTLE = ("#6e7781", "#6e7681")
ACCENT = ("#1a7f37", "#58d36c")
ACCENT_HOVER = ("#15692d", "#76e589")
ACCENT_TEXT = ("#ffffff", "#08130a")
ACCENT_SOFT = ("#dafbe1", "#1d3b24")
RED = ("#cf222e", "#ff6b6b")
YELLOW = ("#9a6700", "#f2cc60")
BLUE = ("#0969da", "#79c0ff")
SELECT_BG = ("#dafbe1", "#23472c")
DISABLED_TEXT = ("#8c959f", "#5c6674")

RADIUS_CARD = 12
RADIUS_CONTROL = 8
RADIUS_BADGE = 10


def normalize_appearance_mode(value: object) -> str:
    text = str(value or "").strip().lower()
    if text in APPEARANCE_MODES:
        return text
    return LABEL_TO_APPEARANCE.get(str(value or "").strip(), "dark")


def is_dark_mode() -> bool:
    return str(ctk.get_appearance_mode()).strip().lower() == "dark"


def resolve_color(color: str | tuple[str, str]) -> str:
    """Resolve a (light, dark) tuple into a concrete hex color string."""
    if isinstance(color, tuple):
        return color[1] if is_dark_mode() else color[0]
    return color


def choose_font(root: tk.Misc) -> str:
    try:
        available = set(tkfont.families(root))
    except tk.TclError:
        available = set()
    for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial"):
        if name in available:
            return name
    return "TkDefaultFont"


def apply_window_icon(window: tk.Misc, resource_path_fn: Callable[[str], Path]) -> None:
    ico = resource_path_fn("assets/icon.ico")
    if ico.is_file():
        try:
            window.iconbitmap(default=str(ico))
        except tk.TclError:
            pass


def center_toplevel(
    dialog: tk.Misc,
    owner: tk.Misc,
    width: int,
    height: int,
) -> None:
    dialog.update_idletasks()
    screen_w = dialog.winfo_screenwidth()
    screen_h = dialog.winfo_screenheight()
    width = min(width, max(420, screen_w - 32))
    height = min(height, max(320, screen_h - 80))
    x = owner.winfo_rootx() + max(0, (owner.winfo_width() - width) // 2)
    y = owner.winfo_rooty() + max(0, (owner.winfo_height() - height) // 2)
    x = max(8, min(x, screen_w - width - 8))
    y = max(8, min(y, screen_h - height - 80))
    dialog.geometry(f"{width}x{height}+{x}+{y}")


def bring_toplevel_front(window: tk.Misc) -> None:
    try:
        if window.winfo_exists():
            window.lift()
            window.focus_set()
    except tk.TclError:
        pass


def apply_ttk_styles(root: tk.Misc, font_family: str) -> None:
    """Configure themed ttk.Treeview styles matching the current light/dark mode."""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    input_bg = resolve_color(INPUT)
    card_alt = resolve_color(CARD_ALT)
    border = resolve_color(BORDER)
    text_fg = resolve_color(TEXT)
    muted_fg = resolve_color(MUTED)
    select_bg = resolve_color(SELECT_BG)

    style.configure(
        "Modern.Treeview",
        background=input_bg,
        fieldbackground=input_bg,
        foreground=text_fg,
        bordercolor=input_bg,
        lightcolor=input_bg,
        darkcolor=input_bg,
        borderwidth=0,
        relief="flat",
        rowheight=28,
        font=(font_family, 9),
    )
    style.map(
        "Modern.Treeview",
        background=[("selected", select_bg)],
        foreground=[("selected", text_fg)],
    )
    style.configure(
        "Modern.Treeview.Heading",
        background=card_alt,
        foreground=muted_fg,
        bordercolor=border,
        lightcolor=card_alt,
        darkcolor=card_alt,
        relief="flat",
        borderwidth=0,
        padding=(8, 6),
        font=(font_family, 9, "bold"),
    )
    style.map("Modern.Treeview.Heading", background=[("active", border)])

    style.configure(
        "ContentIcon.Treeview",
        background=input_bg,
        fieldbackground=input_bg,
        foreground=text_fg,
        bordercolor=input_bg,
        lightcolor=input_bg,
        darkcolor=input_bg,
        borderwidth=0,
        relief="flat",
        rowheight=34,
        font=(font_family, 9),
    )
    style.map(
        "ContentIcon.Treeview",
        background=[("selected", select_bg)],
        foreground=[("selected", text_fg)],
    )
    style.configure(
        "ContentIcon.Treeview.Heading",
        background=card_alt,
        foreground=muted_fg,
        bordercolor=border,
        lightcolor=card_alt,
        darkcolor=card_alt,
        relief="flat",
        borderwidth=0,
        padding=(8, 6),
        font=(font_family, 9, "bold"),
    )
    style.map("ContentIcon.Treeview.Heading", background=[("active", border)])


def configure_textbox_tags(textbox: ctk.CTkTextbox) -> None:
    """Apply resolved hex colors to log textbox tags (must refresh on theme change)."""
    inner = getattr(textbox, "_textbox", textbox)
    tag_colors = {
        "info": TEXT,
        "muted": SUBTLE,
        "success": ACCENT,
        "warning": YELLOW,
        "error": RED,
        "command": BLUE,
        "game": MUTED,
    }
    for tag, color in tag_colors.items():
        inner.tag_configure(tag, foreground=resolve_color(color))


def make_card(
    parent: tk.Misc,
    *,
    fg_color: str | tuple[str, str] = CARD,
    corner_radius: int = RADIUS_CARD,
    border_width: int = 1,
    **kwargs,
) -> ctk.CTkFrame:
    return ctk.CTkFrame(
        parent,
        fg_color=fg_color,
        border_color=BORDER,
        border_width=border_width,
        corner_radius=corner_radius,
        **kwargs,
    )


def make_label(
    parent: tk.Misc,
    text: str = "",
    *,
    font_family: str = "Microsoft YaHei UI",
    size: int = 12,
    weight: str = "normal",
    text_color: str | tuple[str, str] = MUTED,
    **kwargs,
) -> ctk.CTkLabel:
    return ctk.CTkLabel(
        parent,
        text=text,
        text_color=text_color,
        font=ctk.CTkFont(family=font_family, size=size, weight=weight),
        **kwargs,
    )


def make_button(
    parent: tk.Misc,
    text: str,
    command,
    *,
    primary: bool = False,
    danger: bool = False,
    width: int | None = None,
    height: int = 34,
    font_family: str = "Microsoft YaHei UI",
    font_size: int = 12,
    **kwargs,
) -> ctk.CTkButton:
    if primary:
        fg_color = ACCENT
        hover_color = ACCENT_HOVER
        text_color = ACCENT_TEXT
        border_width = 0
        border_color = ACCENT
        weight = "bold"
    elif danger:
        fg_color = CARD_ALT
        hover_color = ("#ffebe9", "#3c1d21")
        text_color = RED
        border_width = 1
        border_color = BORDER
        weight = "normal"
    else:
        fg_color = CARD_ALT
        hover_color = CARD_HOVER
        text_color = TEXT
        border_width = 1
        border_color = BORDER
        weight = "normal"

    options = {
        "text": text,
        "command": command,
        "height": height,
        "corner_radius": RADIUS_CONTROL,
        "fg_color": fg_color,
        "hover_color": hover_color,
        "text_color": text_color,
        "text_color_disabled": DISABLED_TEXT,
        "border_width": border_width,
        "border_color": border_color,
        "font": ctk.CTkFont(family=font_family, size=font_size, weight=weight),
        "cursor": "hand2",
    }
    if width is not None:
        options["width"] = width
    options.update(kwargs)
    return ctk.CTkButton(parent, **options)


def make_entry(
    parent: tk.Misc,
    textvariable: tk.StringVar | None = None,
    *,
    placeholder_text: str = "",
    width: int | None = None,
    height: int = 34,
    font_family: str = "Microsoft YaHei UI",
    font_size: int = 12,
    **kwargs,
) -> ctk.CTkEntry:
    options = {
        "textvariable": textvariable,
        "placeholder_text": placeholder_text,
        "height": height,
        "corner_radius": RADIUS_CONTROL,
        "fg_color": INPUT,
        "text_color": TEXT,
        "placeholder_text_color": MUTED,
        "border_color": BORDER,
        "border_width": 1,
        "font": ctk.CTkFont(family=font_family, size=font_size),
    }
    if width is not None:
        options["width"] = width
    options.update(kwargs)
    return ctk.CTkEntry(parent, **options)


def make_combo(
    parent: tk.Misc,
    variable: tk.StringVar,
    values: list[str] | tuple[str, ...],
    *,
    command: Callable[[str], None] | None = None,
    width: int = 150,
    height: int = 34,
    state: str = "readonly",
    font_family: str = "Microsoft YaHei UI",
    font_size: int = 12,
    **kwargs,
) -> ctk.CTkComboBox:
    safe_values = [str(item) for item in values] or [""]
    return ctk.CTkComboBox(
        parent,
        variable=variable,
        values=safe_values,
        command=command,
        width=width,
        height=height,
        state=state,
        corner_radius=RADIUS_CONTROL,
        fg_color=INPUT,
        border_color=BORDER,
        border_width=1,
        button_color=CARD_ALT,
        button_hover_color=CARD_HOVER,
        dropdown_fg_color=CARD,
        dropdown_hover_color=SELECT_BG,
        dropdown_text_color=TEXT,
        text_color=TEXT,
        text_color_disabled=MUTED,
        font=ctk.CTkFont(family=font_family, size=font_size),
        dropdown_font=ctk.CTkFont(family=font_family, size=font_size),
        **kwargs,
    )


def make_checkbox(
    parent: tk.Misc,
    text: str,
    variable: tk.BooleanVar,
    *,
    command=None,
    font_family: str = "Microsoft YaHei UI",
    font_size: int = 12,
    text_color: str | tuple[str, str] = TEXT,
    **kwargs,
) -> ctk.CTkCheckBox:
    return ctk.CTkCheckBox(
        parent,
        text=text,
        variable=variable,
        command=command,
        checkbox_width=18,
        checkbox_height=18,
        corner_radius=5,
        border_width=2,
        border_color=BORDER,
        fg_color=ACCENT,
        hover_color=ACCENT_HOVER,
        checkmark_color=ACCENT_TEXT,
        text_color=text_color,
        text_color_disabled=MUTED,
        font=ctk.CTkFont(family=font_family, size=font_size),
        **kwargs,
    )


def make_progressbar(
    parent: tk.Misc,
    *,
    height: int = 8,
    **kwargs,
) -> ctk.CTkProgressBar:
    bar = ctk.CTkProgressBar(
        parent,
        height=height,
        corner_radius=height // 2,
        fg_color=INPUT,
        progress_color=ACCENT,
        border_width=1,
        border_color=BORDER,
        **kwargs,
    )
    bar.set(0)
    return bar


def make_treeview(
    parent: tk.Misc,
    columns: tuple[str, ...],
    headings: dict[str, tuple[str, int, str]],
    *,
    height: int = 6,
    stretch_columns: tuple[str, ...] = (),
    horizontal_scroll: bool = False,
    show_tree_column: bool = False,
    tree_heading: tuple[str, int, str] | None = None,
    style_name: str = "Modern.Treeview",
) -> tuple[ctk.CTkFrame, ttk.Treeview, ctk.CTkScrollbar]:
    """Wrap ttk.Treeview and CTkScrollbar inside a rounded border container."""
    container = ctk.CTkFrame(
        parent,
        fg_color=INPUT,
        border_color=BORDER,
        border_width=1,
        corner_radius=RADIUS_CONTROL,
    )
    container.grid_rowconfigure(0, weight=1)
    container.grid_columnconfigure(0, weight=1)

    tree = ttk.Treeview(
        container,
        columns=columns,
        show="tree headings" if show_tree_column else "headings",
        height=height,
        selectmode="browse",
        style=style_name,
    )
    if show_tree_column and tree_heading is not None:
        t_text, t_width, t_anchor = tree_heading
        tree.heading("#0", text=t_text)
        tree.column("#0", width=t_width, minwidth=140, anchor=t_anchor, stretch=True)
    for key in columns:
        text, width, anchor = headings[key]
        tree.heading(key, text=text)
        tree.column(
            key,
            width=width,
            anchor=anchor,
            stretch=(key in stretch_columns) if stretch_columns else True,
        )
    tree.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=4)

    v_scroll = ctk.CTkScrollbar(container, command=tree.yview)
    v_scroll.grid(row=0, column=1, sticky="ns", padx=(2, 4), pady=4)
    tree.configure(yscrollcommand=v_scroll.set)

    if horizontal_scroll:
        h_scroll = ctk.CTkScrollbar(
            container, orientation="horizontal", command=tree.xview
        )
        h_scroll.grid(row=1, column=0, sticky="ew", padx=(4, 0), pady=(0, 4))
        tree.configure(xscrollcommand=h_scroll.set)

    return container, tree, v_scroll


class IntStepper(ctk.CTkFrame):
    """Compact modern integer stepper (- [value] +) replacing tk.Spinbox."""

    def __init__(
        self,
        parent: tk.Misc,
        variable: tk.StringVar,
        *,
        from_: int,
        to: int,
        increment: int = 1,
        entry_width: int = 58,
        font_family: str = "Microsoft YaHei UI",
        command: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            corner_radius=RADIUS_CONTROL,
        )
        self._var = variable
        self._from = int(from_)
        self._to = int(to)
        self._step = max(1, int(increment))
        self._command = command
        self._state = "normal"

        self._minus = ctk.CTkButton(
            self,
            text="−",
            width=28,
            height=28,
            corner_radius=6,
            fg_color="transparent",
            hover_color=CARD_HOVER,
            text_color=TEXT,
            text_color_disabled=DISABLED_TEXT,
            font=ctk.CTkFont(family=font_family, size=13, weight="bold"),
            command=lambda: self._nudge(-self._step),
        )
        self._minus.pack(side="left", padx=(3, 1), pady=2)

        self._entry = ctk.CTkEntry(
            self,
            textvariable=variable,
            width=entry_width,
            height=28,
            border_width=0,
            fg_color="transparent",
            text_color=TEXT,
            justify="center",
            font=ctk.CTkFont(family=font_family, size=12),
        )
        self._entry.pack(side="left", padx=1, pady=2)
        self._entry.bind("<Return>", lambda _e: self._commit())
        self._entry.bind("<FocusOut>", lambda _e: self._commit())

        self._plus = ctk.CTkButton(
            self,
            text="+",
            width=28,
            height=28,
            corner_radius=6,
            fg_color="transparent",
            hover_color=CARD_HOVER,
            text_color=TEXT,
            text_color_disabled=DISABLED_TEXT,
            font=ctk.CTkFont(family=font_family, size=13, weight="bold"),
            command=lambda: self._nudge(self._step),
        )
        self._plus.pack(side="left", padx=(1, 3), pady=2)

    def _current(self) -> int:
        try:
            value = int(str(self._var.get()).strip())
        except (TypeError, ValueError):
            value = self._from
        return max(self._from, min(self._to, value))

    def _nudge(self, delta: int) -> None:
        if self._state == "disabled":
            return
        value = max(self._from, min(self._to, self._current() + delta))
        self._var.set(str(value))
        if self._command is not None:
            self._command()

    def _commit(self) -> None:
        if self._state == "disabled":
            return
        value = self._current()
        self._var.set(str(value))
        if self._command is not None:
            self._command()

    def configure(self, require_redraw: bool = False, **kwargs):  # type: ignore[override]
        if "state" in kwargs:
            state = str(kwargs.pop("state"))
            self._state = state
            self._minus.configure(state=state)
            self._plus.configure(state=state)
            self._entry.configure(state=state)
        if kwargs:
            super().configure(require_redraw=require_redraw, **kwargs)


def resource_path(relative: str) -> Path:
    """Resolve an asset path under the source checkout or PyInstaller bundle."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent.parent))
    return base / relative
