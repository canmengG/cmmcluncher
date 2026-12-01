"""Direct install, queue enqueue, and modpack/archive install mixin for ContentPage."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox


from ...core.content import (
    SORT_OPTIONS,
    build_content_plan,
    content_instance_name,
    content_type_label,
    install_content,
    read_mrpack,
)
from ...core.errors import LauncherError
from ...core.mirrors import source_by_label
from ...core.modpack import (
    build_instance_plan,
    download_and_install_launchable_modpack,
    format_instance_plan,
    install_instance,
    resolve_modpack_dependencies,
)
from ...core.net import (
    CancelledError,
    PauseToken,
    SpeedTracker,
    format_eta,
    format_speed,
    human_size,
)
from ..theme import (
    ACCENT,
    BLUE,
    MUTED,
    RED,
    YELLOW,
)

TYPE_LABELS = {
    "mod": "Mod",
    "modpack": "整合包",
    "datapack": "数据包",
    "resourcepack": "资源包",
    "shader": "光影包",
}
TYPE_BY_LABEL = {label: key for key, label in TYPE_LABELS.items()}
SOURCE_BY_LABEL = {"Modrinth": "modrinth", "CurseForge": "curseforge"}
LOADER_BY_LABEL = {
    "全部": "",
    "Fabric": "fabric",
    "Forge": "forge",
    "NeoForge": "neoforge",
    "Quilt": "quilt",
}
SORT_BY_LABEL = {label: key for key, label in SORT_OPTIONS}
ALL = "全部"



class ContentInstallMixin:
    """Content installation, modpack orchestration, and archive import."""

    # ------------------------------------------------------------------
    # Install
    # ------------------------------------------------------------------

    def _confirm(self, title: str, message: str) -> bool:
        return messagebox.askyesno(title, message, parent=self)

    def _install(self) -> None:
        if self._closed or self._busy:
            return
        project = self._selected_project
        version = self._selected_version
        if project is None or version is None:
            return
        file = version.primary_file
        if file is None:
            self._show_error("无法安装", "该版本没有可下载文件。")
            return
        try:
            game_root = self._game_root_dir()
        except LauncherError as exc:
            self._show_error("游戏目录不可用", str(exc))
            return
        content_type = self._type_id()
        label = content_type_label(content_type)
        if content_type == "modpack":
            instance = content_instance_name(project.slug, version.version_number)
            message = (
                f"项目：{project.title}\n"
                f"版本：{version.version_number}\n"
                f"文件：{file.filename}（{human_size(file.size)}）\n"
                f"游戏版本：{version.game_version_text or '以压缩包声明为准'}\n"
                f"加载器：{version.loader_text or '以压缩包声明为准'}\n"
                f"实例目录：{game_root / 'versions' / instance}\n\n"
                "将下载 .mrpack、校验 SHA-1，并自动安装对应的 Minecraft + "
                "Fabric/Forge/NeoForge/Quilt，创建独立版本；"
                "版本目录本身就是隔离游戏目录。\n\n"
                "是否继续？"
            )
            if not self._confirm("确认下载并安装整合包", message):
                return
            self._start_modpack_install(project, version, file, game_root)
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
            self._show_error("无法安装", str(exc))
            return
        message = (
            f"项目：{project.title}\n"
            f"版本：{version.version_number}\n"
            f"类型：{label}\n"
            f"文件：{plan.filename}（{human_size(plan.size)}）\n"
            f"目标：{plan.dest}\n"
            f"来源：{project.source}\n\n"
            "下载后会校验 SHA-1，并记录到 .mc-launcher-content.json。\n"
            "是否继续？"
        )
        if not self._confirm("确认下载并安装", message):
            return
        self._start_content_install(plan)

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

    def _start_content_install(self, plan) -> None:
        self._install_gen += 1
        generation = self._install_gen
        self._installing = True
        self._install_cancel = threading.Event()
        self._install_pause = PauseToken()
        self._install_speed = SpeedTracker()
        self._set_busy(True, "正在下载…")
        self.cancel_button.configure(state="normal")
        self.pause_button.configure(state="normal", text="暂停")
        self.progress_bar.grid()
        self.progress_label.grid()
        self.progress_bar.set(0)
        self.progress_var.set("0 B")
        try:
            client = self._source().client  # type: ignore[attr-defined]
        except LauncherError:
            client = None
        pause = self._install_pause
        self._log(f"开始下载：{plan.project.title} / {plan.filename}", "info")

        def on_progress(value: int) -> None:
            self._post(
                "install_progress", generation, int(value), int(plan.size), plan.filename
            )

        def worker() -> None:
            try:
                outcome = install_content(
                    plan,
                    client=client,
                    progress=on_progress,
                    cancel=self._install_cancel,
                    pause=pause,
                    confirmed=True,
                    logger=self._thread_log,
                )
            except CancelledError:
                self._post("install_cancelled", generation)
            except Exception as exc:  # noqa: BLE001
                self._post("install_failed", generation, str(exc))
            else:
                self._post(
                    "install_done",
                    generation,
                    outcome.message,
                    str(plan.dest),
                    plan.project.id,
                )

        threading.Thread(target=worker, daemon=True, name="content-install").start()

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

    def _open_modpack_progress(self, status: str) -> None:
        self._installing = True
        self._install_cancel = threading.Event()
        self._install_pause = PauseToken()
        self._install_speed = SpeedTracker()
        self._set_busy(True, status)
        self.cancel_button.configure(state="normal")
        self.pause_button.configure(state="normal", text="暂停")
        self.progress_bar.grid()
        self.progress_label.grid()
        self.progress_bar.set(0)
        self.progress_var.set("0 B")

    def _start_modpack_install(self, project, version, file, game_root: Path) -> None:
        self._install_gen += 1
        generation = self._install_gen
        self._open_modpack_progress("正在安装整合包…")
        client = self._modpack_client()
        source = self._modpack_source()
        java_path = self._selected_java_path()
        pause = self._install_pause
        self._log(f"开始下载整合包：{project.title} / {file.filename}", "info")

        def on_progress(progress) -> None:
            self._post(
                "install_progress",
                generation,
                int(progress.downloaded),
                int(progress.total),
                str(progress.current or progress.phase),
            )

        def worker() -> None:
            try:
                outcome = download_and_install_launchable_modpack(
                    project,
                    version,
                    file,
                    game_root,
                    slug=project.slug,
                    client=client,
                    source=source,
                    java_path=java_path,
                    progress=on_progress,
                    cancel=self._install_cancel,
                    pause=pause,
                    confirmed=True,
                    logger=self._thread_log,
                )
            except CancelledError:
                self._post("install_cancelled", generation)
            except Exception as exc:  # noqa: BLE001
                self._post("install_failed", generation, str(exc))
            else:
                self._post(
                    "modpack_done",
                    generation,
                    outcome.message,
                    str(outcome.instance_dir),
                    project.id,
                    str(outcome.version_id or ""),
                    bool(outcome.launchable),
                )

        threading.Thread(target=worker, daemon=True, name="content-modpack").start()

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
            cf_key = str(self.app._config.get("curseforge_api_key", "")).strip()
            if not cf_key:
                detail += (
                    "\n\n提示：当前未配置 CurseForge API Key，将先安装游戏/加载器并解压 overrides，"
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
        if messagebox.askyesno(
            "加入下载队列",
            "是否把本地整合包加入下载队列？\n\n"
            "选择“是”会在后台依次安装，可在左侧“下载队列”页面中查看进度。\n"
            "选择“否”将立即开始安装。",
            parent=self,
        ):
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
            return
        self._start_archive_install(plan)

    def _start_archive_install(self, plan) -> None:
        self._install_gen += 1
        generation = self._install_gen
        self._open_modpack_progress("正在安装本地整合包…")
        client = self._modpack_client()
        source = self._modpack_source()
        java_path = self._selected_java_path()
        pause = self._install_pause
        self._log(f"开始安装本地整合包：{plan.index.archive}", "info")

        def on_progress(progress) -> None:
            self._post(
                "install_progress",
                generation,
                int(progress.downloaded),
                int(progress.total),
                str(progress.current or progress.phase),
            )

        def worker() -> None:
            try:
                cf_key = str(self.app._config.get("curseforge_api_key", "")).strip()
                outcome = install_instance(
                    plan,
                    confirmed=True,
                    source=source,
                    client=client,
                    java_path=java_path,
                    progress=on_progress,
                    cancel=self._install_cancel,
                    pause=pause,
                    logger=self._thread_log,
                    curseforge_api_key=cf_key,
                )
            except CancelledError:
                self._post("install_cancelled", generation)
            except Exception as exc:  # noqa: BLE001
                self._post("install_failed", generation, str(exc))
            else:
                self._post(
                    "modpack_done",
                    generation,
                    outcome.message,
                    str(outcome.instance_dir),
                    "",
                    str(outcome.version_id or ""),
                    bool(outcome.launchable),
                )

        threading.Thread(target=worker, daemon=True, name="modpack-install").start()

    def _on_install_progress(
        self, generation: int, downloaded: int, total: int, current: str
    ) -> None:
        if generation != self._install_gen:
            return
        fraction = 0.0 if total <= 0 else max(0.0, min(1.0, downloaded / total))
        self.progress_bar.set(fraction)
        parts = [
            f"{human_size(downloaded)} / {human_size(total)}"
            if total > 0
            else human_size(downloaded)
        ]
        paused = self._install_pause is not None and self._install_pause.paused
        if self._install_speed is not None and not paused:
            metrics = self._install_speed.update(downloaded, total)
            speed_txt = format_speed(metrics.bytes_per_sec)
            if speed_txt != "—":
                parts.append(speed_txt)
                eta_txt = format_eta(metrics.eta_seconds)
                if eta_txt != "—":
                    parts.append(f"剩 {eta_txt}")
        self.progress_var.set(" · ".join(parts))
        if current:
            self._status_label_update(f"正在下载：{current}", BLUE)

    def _finish_install(self) -> None:
        self._installing = False
        self._install_cancel = None
        self._install_pause = None
        self._install_speed = None
        self._set_busy(False)
        self.cancel_button.configure(state="disabled")
        self.pause_button.configure(state="disabled", text="暂停")
        self.progress_bar.grid_remove()
        self.progress_label.grid_remove()
        self._refresh_installed()

    def _on_install_done(
        self, generation: int, message: str, dest: str, project_id: str
    ) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_bar.set(1.0)
        self.progress_var.set("完成")
        self._status_label_update("安装完成", ACCENT)
        self._installed_ids.add(str(project_id))
        for iid, project in self._project_map.items():
            if project.id == str(project_id) and self.tree.exists(iid):
                values = list(self.tree.item(iid, "values"))
                if values:
                    values[-1] = "已安装"
                    self.tree.item(iid, values=values, tags=("installed",))
        self._log(f"{message}\n目标：{dest}", "success")
        messagebox.showinfo("安装完成", f"{message}\n\n{dest}", parent=self)

    def _on_modpack_done(
        self,
        generation: int,
        message: str,
        instance: str,
        project_id: str,
        version_id: str = "",
        launchable: bool = False,
    ) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_bar.set(1.0)
        self.progress_var.set("完成")
        if launchable and version_id:
            self._status_label_update("整合包已可启动", ACCENT)
        else:
            self._status_label_update("整合包内容已整理", YELLOW)
        if project_id:
            self._installed_ids.add(str(project_id))
            for iid, project in self._project_map.items():
                if project.id == str(project_id) and self.tree.exists(iid):
                    values = list(self.tree.item(iid, "values"))
                    if values:
                        values[-1] = "已安装"
                        self.tree.item(iid, values=values, tags=("installed",))
        self._log(f"{message}\n实例目录：{instance}", "success")
        if launchable and version_id:
            self.app._preferred_version = version_id
            self.app._refresh_versions()
            messagebox.showinfo(
                "整合包安装完成",
                f"{message}\n\n"
                f"已创建可启动版本：{version_id}\n"
                f"隔离游戏目录：{instance}\n\n"
                "启动器会刷新版本列表并自动选中该实例。",
                parent=self,
            )
        else:
            messagebox.showinfo(
                "整合包内容已整理",
                f"{message}\n\n实例目录：{instance}",
                parent=self,
            )

    def _on_install_failed(self, generation: int, message: str) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_var.set("失败")
        self._status_label_update("安装失败", RED)
        self._log(f"安装失败：{message}", "error")
        self._show_error("安装失败", message)

    def _on_install_cancelled(self, generation: int) -> None:
        if generation != self._install_gen:
            return
        self._finish_install()
        self.progress_var.set("已取消")
        self._status_label_update("已取消", YELLOW)
        self._log(
            "下载已取消；本次下载的文件和未完成分片已删除。", "warning"
        )

    def _toggle_pause(self) -> None:
        if self._install_pause is None:
            return
        paused = self._install_pause.toggle()
        if self._install_speed is not None:
            self._install_speed.reset()
        self.pause_button.configure(text="继续" if paused else "暂停")
        if paused:
            self._status_label_update("已暂停；点击“继续”恢复下载", YELLOW)
            self._log("下载已暂停，未完成分片会保留。", "warning")
        else:
            self._status_label_update("正在继续下载…", BLUE)
            self._log("继续下载。", "info")

    def _cancel_install(self) -> None:
        if self._install_cancel is not None:
            self._install_cancel.set()
            self._status_label_update("正在取消…", YELLOW)
            self.cancel_button.configure(state="disabled")
            self.pause_button.configure(state="disabled")

