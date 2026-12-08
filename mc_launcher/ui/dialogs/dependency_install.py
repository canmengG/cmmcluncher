"""Custom install / dependency selection dialog for ContentPage."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from typing import Callable

import customtkinter as ctk

from ...core.content import (
    ContentInstallPlan,
    ContentVersion,
    DependencyResolutionResult,
    ResolvedDependency,
    build_dependency_plan,
)
from ...core.net import human_size
from ..theme import (
    ACCENT,
    BG,
    BLUE,
    BORDER,
    CARD_ALT,
    MUTED,
    RADIUS_CONTROL,
    RED,
    TEXT,
    YELLOW,
    apply_window_icon,
    bring_toplevel_front,
    center_toplevel,
    make_button,
    make_card,
    make_checkbox,
    make_combo,
    make_label,
    resource_path,
)


def _dep_version_label(version: ContentVersion) -> str:
    size = human_size(version.size_bytes) if version.size_bytes else "—"
    return f"{version.version_number} [{version.type_label}] ({size})"


class _DepRowState:
    def __init__(
        self,
        dep: ResolvedDependency,
        var: tk.BooleanVar,
        ver_var: tk.StringVar,
        versions: list[ContentVersion],
        labels: list[str],
        check_widget: ctk.CTkCheckBox,
        status_var: tk.StringVar,
        status_label: ctk.CTkLabel,
    ) -> None:
        self.dep = dep
        self.var = var
        self.ver_var = ver_var
        self.versions = versions
        self.labels = labels
        self.check_widget = check_widget
        self.status_var = status_var
        self.status_label = status_label
        self.current_plan: ContentInstallPlan | None = dep.plan
        self.current_error: str = dep.error


class DependencyInstallDialog(ctk.CTkToplevel):
    """Allow players to toggle required/optional dependencies and pick versions."""

    def __init__(
        self,
        owner,
        *,
        result: DependencyResolutionResult,
        game_dir: Path,
        content_type: str,
        target_dir: Path | None,
        world_dir: Path | None,
        on_confirm: Callable[[list[ContentInstallPlan]], None],
    ) -> None:
        super().__init__(owner)
        self.owner = owner
        self._font = owner._font_family
        self.result = result
        self._game_dir = Path(game_dir)
        self._content_type = content_type
        self._target_dir = target_dir
        self._world_dir = world_dir
        self._on_confirm = on_confirm
        self._rows: list[_DepRowState] = []

        self.title("自定义安装与前置依赖")
        self.configure(fg_color=BG)
        self.transient(owner)
        self.minsize(640, 440)
        apply_window_icon(self, resource_path)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        center_toplevel(self, owner, 760, 560)
        bring_toplevel_front(self)

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Root summary card
        root_card = make_card(self)
        root_card.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        root_body = ctk.CTkFrame(root_card, fg_color="transparent")
        root_body.pack(fill="x", padx=14, pady=10)

        root_proj = self.result.root_project
        root_ver = self.result.root_version
        root_file = root_ver.primary_file
        size_text = human_size(root_file.size) if root_file else "—"
        make_label(
            root_body,
            f"本体：{root_proj.title}  ·  {root_ver.version_number}",
            font_family=self._font,
            size=14,
            weight="bold",
            text_color=TEXT,
            anchor="w",
        ).pack(anchor="w")
        dest_text = str(self.result.root_plan.dest) if self.result.root_plan else "—"
        make_label(
            root_body,
            f"文件：{root_file.filename if root_file else '—'}（{size_text}）  ·  目标：{dest_text}",
            font_family=self._font,
            size=11,
            text_color=MUTED,
            anchor="w",
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(3, 0))

        # Warnings / incompatible banner (only when present)
        alert_lines: list[str] = []
        for notice in self.result.incompatible:
            suffix = "（本地已安装！）" if notice.installed_locally else ""
            alert_lines.append(f"• 不兼容：{notice.title}{suffix}")
        for warn in self.result.warnings:
            if not warn.startswith("不兼容提醒："):
                alert_lines.append(f"• {warn}")
        if alert_lines:
            warn_card = make_card(self, fg_color=CARD_ALT)
            warn_card.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 8))
            make_label(
                warn_card,
                "\n".join(alert_lines[:6]),
                font_family=self._font,
                size=11,
                text_color=YELLOW,
                anchor="w",
                justify="left",
                wraplength=700,
            ).pack(fill="x", padx=12, pady=8)

        # Dependencies list card
        deps_card = make_card(self)
        deps_card.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 10))
        deps_card.grid_columnconfigure(0, weight=1)
        deps_card.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(deps_card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
        make_label(
            header,
            f"前置依赖清单（共 {len(self.result.dependencies)} 项）",
            font_family=self._font,
            size=13,
            weight="bold",
            text_color=TEXT,
        ).pack(side="left")
        if self.result.embedded_skipped:
            make_label(
                header,
                f"已自动忽略 {len(self.result.embedded_skipped)} 个内置依赖",
                font_family=self._font,
                size=11,
                text_color=MUTED,
            ).pack(side="right")

        scroll = ctk.CTkScrollableFrame(deps_card, fg_color="transparent")
        scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        scroll.grid_columnconfigure(0, weight=1)

        if not self.result.dependencies:
            make_label(
                scroll,
                "当前版本没有额外前置依赖，点击“加入下载队列”即可安装本体。",
                font_family=self._font,
                size=12,
                text_color=MUTED,
                anchor="w",
            ).grid(row=0, column=0, sticky="w", padx=6, pady=12)
        else:
            for idx, dep in enumerate(self.result.dependencies):
                self._add_dep_row(scroll, idx, dep)

        # Footer
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 14))
        footer.grid_columnconfigure(0, weight=1)

        self.summary_var = tk.StringVar(value="")
        make_label(
            footer,
            textvariable=self.summary_var,
            font_family=self._font,
            size=12,
            text_color=MUTED,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.cancel_button = make_button(
            footer,
            "取消",
            self._on_close,
            font_family=self._font,
            width=88,
        )
        self.cancel_button.grid(row=0, column=1, padx=(8, 0))

        self.confirm_button = make_button(
            footer,
            "加入下载队列",
            self._confirm,
            primary=True,
            font_family=self._font,
            width=124,
        )
        self.confirm_button.grid(row=0, column=2, padx=(8, 0))
        if self.result.root_plan is None:
            self.confirm_button.configure(state="disabled")
        self._update_summary()

    def _add_dep_row(
        self, parent: tk.Misc, row_index: int, dep: ResolvedDependency
    ) -> None:
        box = ctk.CTkFrame(
            parent,
            fg_color=CARD_ALT,
            border_color=BORDER,
            border_width=1,
            corner_radius=RADIUS_CONTROL,
        )
        box.grid(row=row_index, column=0, sticky="ew", pady=4)
        box.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(box, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 4))
        top.grid_columnconfigure(0, weight=1)

        var = tk.BooleanVar(value=bool(dep.selected and dep.installable))
        kind_tag = "必需" if dep.dependency_type == "required" else "可选"
        label_text = f"{dep.title}  [{kind_tag} · 第 {dep.depth} 层]"
        check = make_checkbox(
            top,
            label_text,
            var,
            command=self._update_summary,
            font_family=self._font,
            font_size=12,
        )
        check.grid(row=0, column=0, sticky="w")

        versions = list(dep.available_versions[:60])
        labels = [_dep_version_label(v) for v in versions]
        ver_var = tk.StringVar(value="")

        if dep.already_installed:
            check.configure(state="disabled")
            badge_text = (
                f"已安装（{dep.installed_version}）"
                if dep.installed_version
                else "本地已安装"
            )
            make_label(
                top,
                badge_text,
                font_family=self._font,
                size=11,
                weight="bold",
                text_color=ACCENT,
            ).grid(row=0, column=1, sticky="e", padx=(8, 0))
            status_var = tk.StringVar(value="")
            status_label = make_label(box, textvariable=status_var, font_family=self._font, size=11)
        else:
            if versions:
                sel_idx = 0
                if dep.selected_version is not None:
                    for i, v in enumerate(versions):
                        if v.id == dep.selected_version.id:
                            sel_idx = i
                            break
                ver_var.set(labels[sel_idx])
                combo = make_combo(
                    top,
                    ver_var,
                    labels,
                    width=240,
                    height=28,
                    font_family=self._font,
                    font_size=11,
                )
                combo.grid(row=0, column=1, sticky="e", padx=(8, 0))
            else:
                check.configure(state="disabled")
                combo = None

            status_var = tk.StringVar(value="")
            status_label = make_label(
                box,
                textvariable=status_var,
                font_family=self._font,
                size=11,
                text_color=RED if dep.error else MUTED,
                anchor="w",
                wraplength=660,
                justify="left",
            )
            status_label.grid(row=1, column=0, sticky="w", padx=12, pady=(0, 6))

            row_state = _DepRowState(
                dep=dep,
                var=var,
                ver_var=ver_var,
                versions=versions,
                labels=labels,
                check_widget=check,
                status_var=status_var,
                status_label=status_label,
            )
            self._rows.append(row_state)
            self._refresh_row_status(row_state)
            if combo is not None:
                combo.configure(
                    command=lambda _v, rs=row_state: self._on_dep_version_change(rs)
                )
            return

        row_state = _DepRowState(
            dep=dep,
            var=var,
            ver_var=ver_var,
            versions=versions,
            labels=labels,
            check_widget=check,
            status_var=status_var,
            status_label=status_label,
        )
        self._rows.append(row_state)

    def _refresh_row_status(self, row: _DepRowState) -> None:
        if row.current_error or row.current_plan is None:
            row.var.set(False)
            row.check_widget.configure(state="disabled")
            row.status_var.set(row.current_error or "该版本不可用。")
            row.status_label.configure(text_color=RED)
        else:
            row.check_widget.configure(state="normal")
            row.status_var.set(
                f"文件：{row.current_plan.filename} · {human_size(row.current_plan.size)}"
            )
            row.status_label.configure(
                text_color=BLUE if row.dep.dependency_type == "required" else MUTED
            )

    def _on_dep_version_change(self, row: _DepRowState) -> None:
        chosen_label = row.ver_var.get()
        try:
            idx = row.labels.index(chosen_label)
        except ValueError:
            return
        version = row.versions[idx]
        if row.dep.project is None:
            return
        dep_ctype = (
            row.dep.project.project_type
            if row.dep.project.project_type
            in ("mod", "resourcepack", "shader", "datapack")
            else self._content_type
        )
        plan, err = build_dependency_plan(
            row.dep.project,
            version,
            self._game_dir,
            dep_ctype,
            target_dir=self._target_dir if dep_ctype == self._content_type else None,
            world_dir=self._world_dir if dep_ctype == "datapack" else None,
        )
        was_invalid = row.current_plan is None
        row.current_plan = plan
        row.current_error = err
        if plan is not None and was_invalid and row.dep.dependency_type == "required":
            row.var.set(True)
        self._refresh_row_status(row)
        self._update_summary()

    def selected_plans(self) -> list[ContentInstallPlan]:
        plans: list[ContentInstallPlan] = []
        if self.result.root_plan is not None:
            plans.append(self.result.root_plan)
        for row in self._rows:
            if row.var.get() and row.current_plan is not None and not row.current_error:
                plans.append(row.current_plan)
        return plans

    def _update_summary(self) -> None:
        dep_count = sum(
            1
            for row in self._rows
            if row.var.get() and row.current_plan is not None and not row.current_error
        )
        if self.result.root_plan is None:
            self.summary_var.set("本体文件校验未通过，无法加入队列。")
        elif dep_count:
            self.summary_var.set(f"将加入下载队列：1 个本体 + {dep_count} 个前置")
        else:
            self.summary_var.set("将加入下载队列：1 个本体")

    def _confirm(self) -> None:
        plans = self.selected_plans()
        self._on_close()
        if plans:
            self._on_confirm(plans)

    def refresh_theme(self) -> None:
        pass

    def _on_close(self) -> None:
        try:
            self.destroy()
        except tk.TclError:
            pass
