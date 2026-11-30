"""Queue management sidebar page."""

from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from ...core.net import format_eta, format_speed, human_size
from ...core.taskqueue import TaskSnapshot, state_label
from ..theme import (
    ACCENT,
    BLUE,
    MUTED,
    RED,
    TEXT,
    YELLOW,
    IntStepper,
    make_button,
    make_card,
    make_label,
    make_treeview,
    resolve_color,
)


class QueuePage(ctk.CTkFrame):
    """First-class sidebar page for monitoring and controlling the download queue."""

    def __init__(self, master: tk.Misc, owner) -> None:
        super().__init__(master, fg_color="transparent")
        self.owner = owner
        self._font = owner._font_family
        self._selected_id: int | None = None
        self._rows: dict[int, TaskSnapshot] = {}
        self._build()
        self.refresh()
        self.after(600, self._tick)

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header_card = make_card(self)
        header_card.grid(row=0, column=0, sticky="ew")
        header_inner = ctk.CTkFrame(header_card, fg_color="transparent")
        header_inner.pack(fill="x", padx=18, pady=12)
        header_inner.grid_columnconfigure(0, weight=1)

        make_label(
            header_inner,
            "下载队列",
            font_family=self._font,
            size=16,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        self.summary_var = tk.StringVar(value="")
        make_label(
            header_inner,
            textvariable=self.summary_var,
            font_family=self._font,
            size=12,
            text_color=MUTED,
        ).grid(row=0, column=1, sticky="e")
        make_label(
            header_inner,
            "队列按顺序执行；同一游戏目录的下载共享文件锁。未完成任务会在退出时保存，重启后以暂停状态恢复。",
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        list_card = make_card(self)
        list_card.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        list_card.grid_rowconfigure(0, weight=1)
        list_card.grid_columnconfigure(0, weight=1)

        headings = {
            "state": ("状态", 74, "center"),
            "task": ("任务", 210, "w"),
            "progress": ("进度", 68, "center"),
            "speed_eta": ("速度 / 剩余", 142, "center"),
            "size": ("大小", 124, "center"),
            "message": ("信息", 180, "w"),
        }
        table_box, self.tree, _scroll = make_treeview(
            list_card,
            ("state", "task", "progress", "speed_eta", "size", "message"),
            headings,
            height=10,
            stretch_columns=("task", "message"),
        )
        table_box.grid(row=0, column=0, sticky="nsew", padx=14, pady=14)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.refresh_theme()

        controls_card = make_card(self)
        controls_card.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        bottom = ctk.CTkFrame(controls_card, fg_color="transparent")
        bottom.pack(fill="x", padx=16, pady=10)
        bottom.grid_columnconfigure(6, weight=1)

        self.pause_button = make_button(
            bottom, "暂停", self._toggle_pause, font_family=self._font, width=78
        )
        self.pause_button.grid(row=0, column=0)
        self.resume_all_button = make_button(
            bottom,
            "全部继续",
            self._resume_all,
            primary=True,
            font_family=self._font,
            width=92,
        )
        self.resume_all_button.grid(row=0, column=1, padx=(8, 0))
        self.cancel_button = make_button(
            bottom, "取消", self._cancel, font_family=self._font, width=78
        )
        self.cancel_button.grid(row=0, column=2, padx=(8, 0))
        self.remove_button = make_button(
            bottom, "移除", self._remove, font_family=self._font, width=78
        )
        self.remove_button.grid(row=0, column=3, padx=(8, 0))
        self.clear_button = make_button(
            bottom, "清空已结束", self._clear, font_family=self._font, width=98
        )
        self.clear_button.grid(row=0, column=4, padx=(8, 0))

        right_box = ctk.CTkFrame(bottom, fg_color="transparent")
        right_box.grid(row=0, column=7, sticky="e")
        make_label(right_box, "并发", font_family=self._font, size=12).pack(
            side="left", padx=(0, 8)
        )
        self.concurrency_var = tk.StringVar(
            value=str(self.owner.task_queue.max_concurrent)
        )
        self.concurrency_spin = IntStepper(
            right_box,
            self.concurrency_var,
            from_=1,
            to=3,
            entry_width=40,
            font_family=self._font,
            command=self._apply_concurrency,
        )
        self.concurrency_spin.pack(side="left")

        self._update_buttons()

    def refresh_theme(self) -> None:
        for state, color in (
            ("queued", MUTED),
            ("running", BLUE),
            ("paused", YELLOW),
            ("cancelling", YELLOW),
            ("succeeded", ACCENT),
            ("failed", RED),
            ("cancelled", MUTED),
        ):
            self.tree.tag_configure(state, foreground=resolve_color(color))

    def refresh(self) -> None:
        if getattr(self.owner, "_closing", False):
            return
        snapshots = self.owner.task_queue.snapshots()
        rows = {item.id: item for item in snapshots}
        for task_id in list(self._rows):
            if task_id not in rows:
                try:
                    self.tree.delete(str(task_id))
                except tk.TclError:
                    pass
                self._rows.pop(task_id, None)
        for item in snapshots:
            size_text = "—"
            if item.total_bytes:
                size_text = (
                    f"{human_size(item.done_bytes)} / {human_size(item.total_bytes)}"
                )
            elif item.done_bytes:
                size_text = human_size(item.done_bytes)
            speed_eta_text = "—"
            if item.state == "running":
                speed_txt = format_speed(item.speed_bps)
                eta_txt = format_eta(item.eta_seconds)
                if speed_txt != "—" and eta_txt != "—":
                    speed_eta_text = f"{speed_txt} · 剩 {eta_txt}"
                elif speed_txt != "—":
                    speed_eta_text = speed_txt
            values = (
                state_label(item.state),
                item.title,
                f"{item.progress * 100:.1f}%",
                speed_eta_text,
                size_text,
                item.message or "",
            )
            if item.id in self._rows:
                self.tree.item(str(item.id), values=values, tags=(item.state,))
            else:
                self.tree.insert(
                    "",
                    "end",
                    iid=str(item.id),
                    values=values,
                    tags=(item.state,),
                )
            self._rows[item.id] = item
        running = sum(1 for item in snapshots if item.state == "running")
        total_speed = sum(
            item.speed_bps for item in snapshots if item.state == "running"
        )
        queued = sum(1 for item in snapshots if item.state in ("queued", "paused"))
        done = sum(
            1
            for item in snapshots
            if item.state in ("succeeded", "failed", "cancelled")
        )
        run_text = (
            f"运行 {running}（{format_speed(total_speed)}）"
            if running > 0 and total_speed > 0
            else f"运行 {running}"
        )
        self.summary_var.set(
            f"并发上限 {self.owner.task_queue.max_concurrent} · "
            f"{run_text} · 等待 {queued} · 结束 {done}"
        )
        self._update_buttons(snapshots)
        if hasattr(self.owner, "update_queue_badge"):
            self.owner.update_queue_badge(snapshots)

    def _tick(self) -> None:
        if getattr(self.owner, "_closing", False):
            return
        self.refresh()
        has_running = any(item.state == "running" for item in self._rows.values())
        self.after(400 if has_running else 800, self._tick)

    def _on_select(self, _event=None) -> None:
        selection = self.tree.selection()
        self._selected_id = int(selection[0]) if selection else None
        self._update_buttons()

    def _current(self) -> TaskSnapshot | None:
        if self._selected_id is None:
            return None
        return self.owner.task_queue.get(self._selected_id)

    def _update_buttons(self, snapshots: list[TaskSnapshot] | None = None) -> None:
        if snapshots is None:
            snapshots = self.owner.task_queue.snapshots()
        snapshot = self._current()
        state = snapshot.state if snapshot is not None else ""
        self.pause_button.configure(
            state="normal" if state in ("queued", "running", "paused") else "disabled",
            text="继续" if state == "paused" else "暂停",
        )
        self.resume_all_button.configure(
            state="normal"
            if any(item.state == "paused" for item in snapshots)
            else "disabled"
        )
        self.cancel_button.configure(
            state="normal" if state in ("queued", "running", "paused") else "disabled"
        )
        self.remove_button.configure(
            state=(
                "normal"
                if state in ("succeeded", "failed", "cancelled")
                or (snapshot is not None and not snapshot.started_at)
                else "disabled"
            )
        )
        self.clear_button.configure(
            state=(
                "normal"
                if any(
                    item.state in ("succeeded", "failed", "cancelled")
                    for item in snapshots
                )
                else "disabled"
            )
        )

    def _toggle_pause(self) -> None:
        snapshot = self._current()
        if snapshot is None:
            return
        if snapshot.state == "paused":
            self.owner.task_queue.resume(snapshot.id)
        elif snapshot.state in ("queued", "running"):
            self.owner.task_queue.pause(snapshot.id)
        self.refresh()

    def _resume_all(self) -> None:
        self.owner.task_queue.resume_all()
        self.refresh()

    def _cancel(self) -> None:
        snapshot = self._current()
        if snapshot is not None:
            self.owner.task_queue.cancel(snapshot.id)
            self.refresh()

    def _remove(self) -> None:
        snapshot = self._current()
        if snapshot is not None and self.owner.task_queue.remove(snapshot.id):
            self._selected_id = None
            self.refresh()

    def _clear(self) -> None:
        self.owner.task_queue.clear_finished()
        self._selected_id = None
        self.refresh()

    def _apply_concurrency(self) -> None:
        try:
            value = int(str(self.concurrency_var.get()).strip())
        except (TypeError, ValueError):
            value = 1
        value = self.owner.task_queue.set_max_concurrent(value)
        self.concurrency_var.set(str(value))
        self.owner._config["queue_concurrency"] = value
        self.owner._save_config()
        self.refresh()
