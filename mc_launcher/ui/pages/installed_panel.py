"""Local installed content management panel (toggle, remove, manual update check)."""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from ...core.content import ContentError, list_worlds, validate_world_dir
from ...core.installed import (
    InstalledItem,
    UpdateCandidate,
    check_installed_updates,
    remove_installed_item,
    resolve_content_dir,
    scan_installed_items,
    toggle_installed_item,
)
from ...core.net import human_size
from ...core.paths import normalize_game_root, version_game_dir
from ...core.version import base_game_version
from ...core.version_admin import detect_loader
from ..theme import (
    ACCENT,
    ACCENT_HOVER,
    BLUE,
    CARD,
    CARD_HOVER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    RED,
    TEXT,
    YELLOW,
    make_button,
    make_card,
    make_combo,
    make_entry,
    make_label,
    make_treeview,
    resolve_color,
)

MANAGED_TYPE_LABELS = {
    "mod": "Mod",
    "resourcepack": "资源包",
    "shader": "光影包",
    "datapack": "数据包",
}
MANAGED_TYPE_BY_LABEL = {label: key for key, label in MANAGED_TYPE_LABELS.items()}


class InstalledContentPanel(ctk.CTkFrame):
    """Manage locally installed mods, resource packs, shaders, and datapacks."""

    def __init__(self, master: tk.Misc, app) -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.font = app._font_family
        self._closed = False
        self._busy = False
        self._gen = 0
        self._queue: queue.Queue[tuple[str, tuple]] = queue.Queue()
        self._items: list[InstalledItem] = []
        self._shown_items: list[InstalledItem] = []
        self._item_map: dict[str, InstalledItem] = {}
        self._candidates: dict[str, UpdateCandidate] = {}
        self._world_map: dict[str, Path] = {}

        self._build_variables()
        self._build_ui()
        self.after(80, self._poll)

    @property
    def busy(self) -> bool:
        return self._busy

    def _build_variables(self) -> None:
        self.type_var = tk.StringVar(value="Mod")
        self.world_var = tk.StringVar(value="（没有找到世界）")
        self.filter_var = tk.StringVar()
        self.count_var = tk.StringVar(value="已安装 0 项")
        self.target_hint_var = tk.StringVar(value="管理目录：—")
        self.status_var = tk.StringVar(
            value="可在此启用/禁用、删除文件，或手动点击“检查更新”"
        )

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Controls card
        top = make_card(self)
        top.grid(row=0, column=0, sticky="ew")
        top_body = ctk.CTkFrame(top, fg_color="transparent")
        top_body.pack(fill="x", padx=16, pady=10)
        top_body.grid_columnconfigure(5, weight=1)

        make_label(top_body, "目录类型", font_family=self.font, size=12).grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=2
        )
        self.type_combo = make_combo(
            top_body,
            self.type_var,
            list(MANAGED_TYPE_LABELS.values()),
            command=lambda _v: self._on_type_change(),
            width=116,
            font_family=self.font,
        )
        self.type_combo.grid(row=0, column=1, sticky="w", padx=(0, 10), pady=2)

        self.world_label = make_label(top_body, "世界", font_family=self.font, size=12)
        self.world_label.grid(row=0, column=2, sticky="w", padx=(0, 6), pady=2)
        self.world_combo = make_combo(
            top_body,
            self.world_var,
            ["（没有找到世界）"],
            command=lambda _v: self.refresh_list(),
            width=150,
            font_family=self.font,
        )
        self.world_combo.grid(row=0, column=3, sticky="w", padx=(0, 10), pady=2)

        make_label(top_body, "筛选", font_family=self.font, size=12).grid(
            row=0, column=4, sticky="w", padx=(0, 6), pady=2
        )
        self.filter_entry = make_entry(
            top_body,
            self.filter_var,
            placeholder_text="按名称或文件名过滤…",
            font_family=self.font,
        )
        self.filter_entry.grid(row=0, column=5, sticky="ew", padx=(0, 10), pady=2)
        self.filter_entry.bind("<KeyRelease>", lambda _e: self._populate_tree())

        btns = ctk.CTkFrame(top_body, fg_color="transparent")
        btns.grid(row=0, column=6, sticky="e", pady=2)
        self.refresh_button = make_button(
            btns, "刷新", self.refresh_list, font_family=self.font, width=66
        )
        self.refresh_button.pack(side="left")
        self.open_dir_button = make_button(
            btns, "打开目录", self._open_folder, font_family=self.font, width=88
        )
        self.open_dir_button.pack(side="left", padx=(6, 0))
        self.check_updates_button = make_button(
            btns,
            "检查更新",
            self.check_updates,
            primary=True,
            font_family=self.font,
            width=96,
        )
        self.check_updates_button.pack(side="left", padx=(6, 0))

        make_label(
            top_body,
            textvariable=self.target_hint_var,
            font_family=self.font,
            size=11,
            text_color=MUTED,
            anchor="w",
        ).grid(row=1, column=0, columnspan=7, sticky="w", pady=(6, 0))

        # Tree card
        list_card = make_card(self)
        list_card.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        list_card.grid_rowconfigure(1, weight=1)
        list_card.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(list_card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))
        header.grid_columnconfigure(0, weight=1)
        make_label(
            header,
            textvariable=self.count_var,
            font_family=self.font,
            size=13,
            weight="bold",
            text_color=TEXT,
        ).grid(row=0, column=0, sticky="w")
        make_label(
            header,
            "禁用采用 .disabled 后缀；未记录 Mod 可通过 Modrinth SHA-1 识别更新",
            font_family=self.font,
            size=11,
            text_color=MUTED,
        ).grid(row=0, column=1, sticky="e")

        headings = {
            "name": ("名称", 200, "w"),
            "state": ("状态", 70, "center"),
            "current": ("当前版本", 130, "w"),
            "update": ("可用更新", 130, "w"),
            "source": ("来源", 88, "center"),
            "size": ("大小", 80, "e"),
            "filename": ("文件名", 210, "w"),
        }
        table_box, self.tree, _scroll = make_treeview(
            list_card,
            ("name", "state", "current", "update", "source", "size", "filename"),
            headings,
            height=11,
            stretch_columns=("name", "filename"),
        )
        table_box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 12))
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_action_states())
        self.refresh_theme()

        # Action bar
        bottom_card = make_card(self)
        bottom_card.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        bottom = ctk.CTkFrame(bottom_card, fg_color="transparent")
        bottom.pack(fill="x", padx=16, pady=10)
        bottom.grid_columnconfigure(0, weight=1)

        self.status_label = make_label(
            bottom,
            textvariable=self.status_var,
            font_family=self.font,
            size=12,
            text_color=MUTED,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="ew")

        self.toggle_button = make_button(
            bottom, "启用 / 禁用", self.toggle_selected, font_family=self.font, width=102
        )
        self.toggle_button.grid(row=0, column=1, padx=(8, 0))
        self.delete_button = make_button(
            bottom,
            "删除",
            self.delete_selected,
            danger=True,
            font_family=self.font,
            width=72,
        )
        self.delete_button.grid(row=0, column=2, padx=(8, 0))
        self.update_selected_button = make_button(
            bottom, "更新选中", self.update_selected, font_family=self.font, width=92
        )
        self.update_selected_button.grid(row=0, column=3, padx=(8, 0))
        self.update_all_button = make_button(
            bottom,
            "全部更新",
            self.update_all,
            primary=True,
            font_family=self.font,
            width=96,
        )
        self.update_all_button.grid(row=0, column=4, padx=(8, 0))

        self._sync_world_visibility()
        self._update_action_states()

    def refresh_theme(self) -> None:
        self.tree.tag_configure("enabled", foreground=resolve_color(ACCENT))
        self.tree.tag_configure("disabled", foreground=resolve_color(MUTED))
        self.tree.tag_configure("update", foreground=resolve_color(YELLOW))

    # ------------------------------------------------------------------
    # Context & scanning
    # ------------------------------------------------------------------

    def _type_id(self) -> str:
        return MANAGED_TYPE_BY_LABEL.get(self.type_var.get(), "mod")

    def _game_dir(self) -> Path:
        text = self.app.game_dir_var.get().strip()
        if not text:
            raise ContentError("请先在“启动游戏”页选择游戏目录。")
        root = normalize_game_root(text)
        if self.app.isolation_var.get() and self.app.selected_version is not None:
            return version_game_dir(self.app.selected_version)
        return root.root

    def _world_path(self) -> Path | None:
        if self._type_id() != "datapack":
            return None
        path = self._world_map.get(self.world_var.get())
        if path is None:
            return None
        return validate_world_dir(path)

    def _sync_world_visibility(self) -> None:
        if self._type_id() == "datapack":
            self.world_label.grid()
            self.world_combo.grid()
        else:
            self.world_label.grid_remove()
            self.world_combo.grid_remove()

    def _on_type_change(self) -> None:
        self._candidates.clear()
        self._sync_world_visibility()
        self.refresh_context()

    def refresh_context(self) -> None:
        if self._closed:
            return
        try:
            game_dir = self._game_dir()
            worlds = list_worlds(game_dir)
        except ContentError:
            worlds = []
        self._world_map = {item.name: item.path for item in worlds}
        values = [item.name for item in worlds] or ["（没有找到世界）"]
        self.world_combo.configure(values=values)
        if self.world_var.get() not in self._world_map:
            self.world_var.set(values[0])
        self.refresh_list()

    def refresh_list(self, *, clear_updates: bool = False) -> None:
        if self._closed:
            return
        if clear_updates:
            self._candidates.clear()
        content_type = self._type_id()
        try:
            game_dir = self._game_dir()
            world_dir = self._world_path()
            if content_type == "datapack" and world_dir is None:
                self._items = []
                self.target_hint_var.set("管理目录：请选择包含 level.dat 的世界")
            else:
                target = resolve_content_dir(game_dir, content_type, world_dir=world_dir)
                self.target_hint_var.set(f"管理目录：{target}")
                self._items = scan_installed_items(
                    game_dir, content_type, world_dir=world_dir
                )
        except ContentError as exc:
            self._items = []
            self.target_hint_var.set(f"管理目录：{exc}")
        self._populate_tree()

    def _populate_tree(self, select_filename: str | None = None) -> None:
        previous = select_filename or self._selected_filename()
        self.tree.delete(*self.tree.get_children())
        self._item_map.clear()
        needle = self.filter_var.get().strip().lower()
        shown: list[InstalledItem] = []
        for item in self._items:
            if needle and needle not in item.display_name.lower() and needle not in item.filename.lower():
                continue
            shown.append(item)
        self._shown_items = shown

        updates_found = 0
        for item in shown:
            cand = self._candidates.get(str(item.path))
            update_text = "—"
            if cand is not None:
                update_text = f"→ {cand.new_version}"
                updates_found += 1
                tag = "update"
            else:
                tag = "enabled" if item.enabled else "disabled"
            iid = str(item.path)
            self._item_map[iid] = item
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    item.display_name,
                    item.state_text,
                    item.version_text,
                    update_text,
                    item.source_label,
                    item.size_text,
                    item.filename,
                ),
                tags=(tag,),
            )

        summary = f"已安装 {len(shown)} 项"
        if len(shown) != len(self._items):
            summary += f" / 共 {len(self._items)} 项"
        if updates_found:
            summary += f" · 可更新 {updates_found} 项"
        self.count_var.set(summary)

        if previous:
            match_iid = next(
                (iid for iid, item in self._item_map.items() if item.filename == previous or iid == previous),
                None,
            )
            if match_iid and self.tree.exists(match_iid):
                self.tree.selection_set(match_iid)
                self.tree.focus(match_iid)
        self._update_action_states()

    def _selected_item(self) -> InstalledItem | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return self._item_map.get(sel[0])

    def _selected_filename(self) -> str | None:
        item = self._selected_item()
        return item.filename if item is not None else None

    def _update_action_states(self) -> None:
        item = self._selected_item()
        has_sel = item is not None and not self._busy
        self.toggle_button.configure(state="normal" if has_sel else "disabled")
        self.delete_button.configure(state="normal" if has_sel else "disabled")
        has_sel_update = bool(item is not None and str(item.path) in self._candidates and not self._busy)
        self.update_selected_button.configure(state="normal" if has_sel_update else "disabled")
        has_any_update = bool(self._candidates and not self._busy)
        self.update_all_button.configure(state="normal" if has_any_update else "disabled")
        self.check_updates_button.configure(state="disabled" if self._busy else "normal")
        self.refresh_button.configure(state="disabled" if self._busy else "normal")
        self.type_combo.configure(state="disabled" if self._busy else "readonly")

    def _set_status(self, text: str, color: str | tuple[str, str] = MUTED) -> None:
        self.status_var.set(text)
        self.status_label.configure(text_color=color)

    # ------------------------------------------------------------------
    # Actions: toggle / delete / open folder / check updates
    # ------------------------------------------------------------------

    def _open_folder(self) -> None:
        try:
            game_dir = self._game_dir()
            world_dir = self._world_path()
            if self._type_id() == "datapack" and world_dir is None:
                raise ContentError("请先选择一个有效世界。")
            target = resolve_content_dir(game_dir, self._type_id(), world_dir=world_dir)
            target.mkdir(parents=True, exist_ok=True)
        except (ContentError, OSError) as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self)
            return
        if os.name == "nt":
            try:
                os.startfile(str(target))
            except OSError as exc:
                messagebox.showerror("无法打开目录", str(exc), parent=self)

    def toggle_selected(self) -> InstalledItem | None:
        item = self._selected_item()
        if item is None:
            return None
        if getattr(self.app, "process", None) is not None:
            messagebox.showwarning("游戏正在运行", "请先关闭游戏后再修改已安装文件。", parent=self)
            return None
        try:
            updated = toggle_installed_item(
                item,
                game_dir=self._game_dir(),
                world_dir=self._world_path(),
            )
        except ContentError as exc:
            messagebox.showerror("切换状态失败", str(exc), parent=self)
            return None

        cand = self._candidates.pop(str(item.path), None)
        if cand is not None:
            # Refresh candidate path reference if toggled while an update was cached
            from dataclasses import replace as dc_replace

            new_plan = dc_replace(cand.plan, replace_path=updated.path)
            self._candidates[str(updated.path)] = dc_replace(cand, item=updated, plan=new_plan)

        action_label = "已启用" if updated.enabled else "已禁用"
        self.app._append_log(f"{action_label} {updated.filename}", "info")
        self._set_status(f"{action_label}：{updated.filename}", ACCENT if updated.enabled else MUTED)
        self.refresh_list()
        self._populate_tree(select_filename=updated.filename)
        return updated

    def delete_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        if getattr(self.app, "process", None) is not None:
            messagebox.showwarning("游戏正在运行", "请先关闭游戏后再删除已安装文件。", parent=self)
            return None
        if not messagebox.askyesno(
            "删除已安装文件",
            f"确定永久删除以下文件吗？此操作不可撤销：\n\n{item.path}",
            parent=self,
        ):
            return
        try:
            remove_installed_item(
                item,
                game_dir=self._game_dir(),
                world_dir=self._world_path(),
            )
        except ContentError as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)
            return
        self._candidates.pop(str(item.path), None)
        self.app._append_log(f"已删除 {item.filename}", "warning")
        self._set_status(f"已删除：{item.filename}", YELLOW)
        self.refresh_list()

    def _effective_game_version_and_loader(self) -> tuple[str, str]:
        version = ""
        loader = ""
        summary = getattr(self.app, "selected_version", None)
        root_info = getattr(self.app, "root_info", None)
        if summary is not None:
            version = (
                base_game_version(root_info, summary)
                if root_info is not None
                else summary.version_id
            )
            detected = detect_loader(summary).lower()
            if detected in ("fabric", "forge", "neoforge", "quilt"):
                loader = detected
        return version, loader

    def check_updates(self) -> None:
        if self._busy:
            return
        self.refresh_list(clear_updates=True)
        if not self._items:
            self._set_status("当前目录没有可检查更新的文件。", MUTED)
            return
        try:
            game_dir = self._game_dir()
            world_dir = self._world_path()
        except ContentError as exc:
            messagebox.showwarning("无法检查更新", str(exc), parent=self)
            return

        content_type = self._type_id()
        if content_type == "datapack" and world_dir is None:
            messagebox.showwarning("缺少世界", "检查数据包更新前请先选择世界。", parent=self)
            return

        game_version, loader = self._effective_game_version_and_loader()
        cf_key = str(self.app._config.get("curseforge_api_key", "")).strip()
        items = list(self._items)
        self._busy = True
        self._gen += 1
        gen = self._gen
        self._update_action_states()
        self._set_status(
            f"正在检查 {len(items)} 项更新（目标 {game_version or '不限'} / {loader or '全部'}）…",
            BLUE,
        )

        def worker() -> None:
            try:
                candidates, warnings = check_installed_updates(
                    items,
                    game_dir=game_dir,
                    content_type=content_type,
                    game_version=game_version,
                    loader=loader,
                    world_dir=world_dir,
                    curseforge_api_key=cf_key,
                    logger=lambda msg: self._post("log", str(msg)),
                )
                self._post("updates", gen, candidates, warnings)
            except Exception as exc:  # noqa: BLE001
                self._post("error", gen, str(exc))

        threading.Thread(target=worker, daemon=True, name="installed-updates").start()

    def _post(self, event: str, *payload) -> None:
        self._queue.put((event, payload))

    def _poll(self) -> None:
        if self._closed:
            return
        try:
            while True:
                event, payload = self._queue.get_nowait()
                if event == "log":
                    self.app._append_log(payload[0], "muted")
                elif event == "updates":
                    self._on_updates_checked(*payload)
                elif event == "error":
                    self._on_check_error(*payload)
        except queue.Empty:
            pass
        if not self._closed:
            try:
                self.after(80, self._poll)
            except tk.TclError:
                pass

    def _on_updates_checked(
        self,
        gen: int,
        candidates: list[UpdateCandidate],
        warnings: list[str],
    ) -> None:
        if gen != self._gen or self._closed:
            return
        self._busy = False
        self._candidates = {str(cand.item.path): cand for cand in candidates}
        for warn in warnings:
            self.app._append_log(warn, "warning")
        self._populate_tree()
        if candidates:
            self._set_status(
                f"检查完成：发现 {len(candidates)} 项可用更新，确认后可加入下载队列。",
                YELLOW,
            )
            self.app._append_log(f"检查更新完成：发现 {len(candidates)} 项可用更新。", "info")
        else:
            self._set_status("检查完成：未发现可更新项。", ACCENT)

    def _on_check_error(self, gen: int, message: str) -> None:
        if gen != self._gen or self._closed:
            return
        self._busy = False
        self._update_action_states()
        self._set_status("检查更新失败", RED)
        self.app._append_log(f"检查更新失败：{message}", "error")

    def _enqueue_updates(self, candidates: list[UpdateCandidate]) -> None:
        if not candidates:
            return
        preview = "\n".join(
            f"• {c.item.display_name}：{c.current_version} → {c.new_version} ({human_size(c.file.size)})"
            for c in candidates[:8]
        )
        if len(candidates) > 8:
            preview += f"\n… 另有 {len(candidates) - 8} 项"
        if not messagebox.askyesno(
            "确认加入更新队列",
            f"将下载并通过 SHA-1 校验后原子替换旧文件（共 {len(candidates)} 项）：\n\n"
            f"{preview}\n\n确定加入下载队列吗？",
            parent=self,
        ):
            return
        for cand in candidates:
            self.app.enqueue_content_install(
                cand.plan,
                title=f"更新 {cand.item.display_name} {cand.new_version}",
                detail=str(cand.plan.dest),
            )
            self._candidates.pop(str(cand.item.path), None)
        self._populate_tree()
        self._set_status(
            f"已将 {len(candidates)} 项更新加入队列，可在“下载队列”查看进度。",
            ACCENT,
        )

    def update_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        cand = self._candidates.get(str(item.path))
        if cand is not None:
            self._enqueue_updates([cand])

    def update_all(self) -> None:
        if self._candidates:
            self._enqueue_updates(list(self._candidates.values()))

    def shutdown(self) -> None:
        self._closed = True
