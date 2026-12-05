"""Queue enqueue and modpack/archive import mixin for ContentPage."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox

from ...core.cf_key import resolve_curseforge_api_key
from ...core.content import (
    build_content_plan,
    content_instance_name,
    content_type_label,
    read_mrpack,
)
from ...core.errors import LauncherError
from ...core.mirrors import source_by_label
from ...core.modpack import (
    build_instance_plan,
    format_instance_plan,
    resolve_modpack_dependencies,
)
from ...core.net import human_size
from ..theme import (
    ACCENT,
    MUTED,
    RED,
)


class ContentInstallMixin:
    """Content queue enqueue and local modpack archive import."""

    # ------------------------------------------------------------------
    # Install (unified through TaskQueue)
    # ------------------------------------------------------------------

    def _confirm(self, title: str, message: str) -> bool:
        return messagebox.askyesno(title, message, parent=self)

    def _enqueue_selected(self) -> None:
        if self._closed or self._busy:
            return
        project = self._selected_project
        version = self._selected_version
        if project is None or version is None:
            return
        file = version.primary_file
        if file is None:
            self._show_error("无法加入队列", "该版本没有可下载文件。")
            return
        try:
            game_root = self._game_root_dir()
        except LauncherError as exc:
            self._show_error("游戏目录不可用", str(exc))
            return
        content_type = self._type_id()
        label = content_type_label(content_type)
        workers = self.app._threads_value()
        deep = bool(self.app.deep_verify_var.get())
        if content_type == "modpack":
            instance = content_instance_name(project.slug, version.version_number)
            message = (
                f"项目：{project.title}\n"
                f"版本：{version.version_number}\n"
                f"文件：{file.filename}（{human_size(file.size)}）\n"
                f"实例目录：{game_root / 'versions' / instance}\n\n"
                "将加入下载队列，在后台依次下载 .mrpack 并安装对应的 "
                "Minecraft + 加载器。队列可在左侧“下载队列”页面查看、暂停或取消。\n\n"
                "是否加入队列？"
            )
            if not self._confirm("加入下载队列", message):
                return
            self.app.enqueue_modpack_install(
                project,
                version,
                file,
                game_root,
                source=self._modpack_source(),
                client=self._modpack_client(),
                java_path=self._selected_java_path(),
                deep=deep,
                workers=workers,
            )
            self._status_label_update("已加入下载队列", ACCENT)
            self._log(f"已加入下载队列：{project.title} / {version.version_number}", "success")
            return

        world_dir: Path | None = None
        try:
            game_dir = self._game_dir()
            if content_type == "datapack":
                world_dir = self._world_path()
            target = self._target_dir()
            plan = build_content_plan(
                project,
                version,
                file,
                game_dir,
                content_type,
                target_dir=target,
                world_dir=world_dir,
            )
            if plan.dest.exists():
                if not self._confirm(
                    "文件已存在",
                    f"目标文件已存在：\n{plan.dest}\n\n确定覆盖吗？",
                ):
                    return
                plan = build_content_plan(
                    project,
                    version,
                    file,
                    game_dir,
                    content_type,
                    target_dir=target,
                    world_dir=world_dir,
                    overwrite=True,
                )
        except LauncherError as exc:
            self._show_error("无法加入队列", str(exc))
            return
        message = (
            f"项目：{project.title}\n"
            f"版本：{version.version_number}\n"
            f"类型：{label}\n"
            f"文件：{plan.filename}（{human_size(plan.size)}）\n"
            f"目标：{plan.dest}\n\n"
            "将加入下载队列，在后台依次下载并校验 SHA-1。\n"
            "队列可在左侧“下载队列”页面查看、暂停或取消。\n\n是否加入队列？"
        )
        if not self._confirm("加入下载队列", message):
            return
        try:
            client = self._source().client
        except LauncherError:
            client = None
        self.app.enqueue_content_install(
            plan,
            client=client,
            title=f"下载 {label} {project.title} / {version.version_number}",
            detail=str(plan.dest),
        )
        self._status_label_update("已加入下载队列", ACCENT)
        self._log(f"已加入下载队列：{plan.filename}", "success")

    def _modpack_client(self):
        try:
            return self._source().client  # type: ignore[attr-defined]
        except LauncherError:
            return None

    def _modpack_source(self):
        return source_by_label(self.app.dl_source_var.get())

    def _selected_java_path(self) -> Path | None:
        text = self.app.java_var.get().strip()
        path = Path(text) if text else None
        return path if path is not None and path.is_file() else None

    def _install_from_archive(self) -> None:
        if self._closed or self._busy:
            return
        path = filedialog.askopenfilename(
            parent=self,
            title="选择整合包压缩包（.mrpack / .zip）",
            filetypes=(
                ("Modrinth 整合包", "*.mrpack"),
                ("ZIP 压缩包", "*.zip"),
                ("所有文件", "*.*"),
            ),
        )
        if not path:
            return
        try:
            game_root = self._game_root_dir()
        except LauncherError as exc:
            self._show_error("游戏目录不可用", str(exc))
            return
        self._inspect_gen += 1
        generation = self._inspect_gen
        self._set_busy(True, "正在检查压缩包…")
        self._log(f"正在检查整合包压缩包：{path}", "info")

        def worker() -> None:
            try:
                index = read_mrpack(Path(path))
                dependencies = resolve_modpack_dependencies(index)
                plan = build_instance_plan(index, game_root, launch=True)
            except Exception as exc:  # noqa: BLE001
                self._post("archive_failed", generation, str(exc))
            else:
                self._post(
                    "archive_ready", generation, str(path), plan, dependencies
                )

        threading.Thread(target=worker, daemon=True, name="modpack-inspect").start()

    def _on_archive_failed(self, generation: int, message: str) -> None:
        if generation != self._inspect_gen:
            return
        self._set_busy(False)
        self._status_label_update("压缩包无效", RED)
        self._log(f"整合包压缩包检查失败：{message}", "error")
        self._show_error("无法安装该压缩包", message)

    def _on_archive_ready(self, generation: int, path: str, plan, dependencies) -> None:
        if generation != self._inspect_gen:
            return
        self._set_busy(False)
        detail = format_instance_plan(plan)
        if plan.index.format == "curseforge" and plan.index.curseforge_files:
            cf_key = resolve_curseforge_api_key()
            if not cf_key:
                detail += (
                    "\n\n提示：当前构建未内置 CurseForge API Key，将先安装游戏/加载器并解压 overrides，"
                    "同时在实例目录生成 curseforge-manual-downloads.txt 手动下载清单。"
                )
        if not dependencies.launchable and dependencies.reason:
            detail += f"\n\n注意：{dependencies.reason}"
        if not self._confirm(
            "确认安装本地整合包",
            f"{detail}\n\n压缩包：{path}\n\n"
            "将校验 ZIP、下载缺失内容并创建隔离实例。是否继续？",
        ):
            self._status_label_update("已取消", MUTED)
            return

        overwrite = False
        if plan.version_dir.exists() and any(plan.version_dir.iterdir()):
            if messagebox.askyesno(
                "实例已存在",
                f"实例版本目录已存在：\n{plan.version_dir}\n\n"
                "是否覆盖同名文件并更新这个实例？\n"
                "选择“否”将只补齐缺失文件，遇到不同内容的同名文件会报错。",
                parent=self,
            ):
                overwrite = True
        if overwrite:
            plan = replace(plan, overwrite=True)
        self.app.enqueue_archive_install(
            plan,
            source=self._modpack_source(),
            client=self._modpack_client(),
            java_path=self._selected_java_path(),
            deep=bool(self.app.deep_verify_var.get()),
            workers=self.app._threads_value(),
        )
        self._status_label_update("已加入下载队列", ACCENT)
        self._log(f"已加入下载队列：{plan.index.name}", "success")

