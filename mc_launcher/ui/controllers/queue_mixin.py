"""Task-queue controller mixin for LauncherApp."""

from __future__ import annotations

from pathlib import Path
from tkinter import messagebox


from ...core.content import get_content_source, install_content, read_mrpack
from ...core.errors import LauncherError
from ...core.loaders import (
    install_selected,
)
from ...core.mirrors import (
    get_source,
    loader_allowed_hosts,
    source_by_label,
)
from ...core.modpack import (
    build_instance_plan,
    download_and_install_launchable_modpack,
    install_instance,
)
from ...core.net import (
    CONTENT_HOSTS,
    HttpClient,
    human_size,
)
from ...core.paths import (
    ensure_game_root,
)
from ...core.taskqueue import (
    TaskResult,
    content_task_spec,
    install_task_spec,
    modpack_archive_task_spec,
    modpack_online_task_spec,
    parse_modpack_archive_spec,
    parse_modpack_online_spec,
    rebuild_content_plan,
    validate_install_spec,
)
from ..theme import (
    ACCENT,
    ACCENT_TEXT,
    YELLOW,
)


class QueueControllerMixin:
    """Queue callbacks, runner assembly, and enqueue helpers."""

    def update_queue_badge(self, snapshots=None) -> None:
        if not hasattr(self, "queue_badge_label"):
            return
        if snapshots is None:
            snapshots = self.task_queue.snapshots()
        active = sum(
            1 for item in snapshots if item.state in ("queued", "running", "cancelling")
        )
        paused = sum(1 for item in snapshots if item.state == "paused")
        pending = active + paused
        if pending > 0:
            self.queue_badge_label.configure(
                text=str(pending),
                fg_color=ACCENT if active else YELLOW,
                text_color=ACCENT_TEXT,
            )
            self.queue_badge_label.grid()
        else:
            self.queue_badge_label.grid_remove()


    # ------------------------------------------------------------------
    # Download queue
    # ------------------------------------------------------------------

    def _queue_changed(self) -> None:
        """Called from queue worker threads; marshal to the UI thread."""
        self._post("queue_changed")

    def _queue_log(self, message: str, level: str = "info") -> None:
        self._post("log", message, level)

    def _event_queue_changed(self) -> None:
        if self._closing:
            return
        snapshots = self.task_queue.snapshots()
        self.update_queue_badge(snapshots)
        if hasattr(self, "queue_page"):
            self.queue_page.refresh()

    def _announce_restored_queue(self) -> None:
        if self._closing:
            return
        restored = self.task_queue.restored_count
        if restored:
            self._append_log(
                f"已从上次会话恢复 {restored} 个未完成的下载队列任务（已暂停），"
                "可在左侧“下载队列”页面继续。",
                "info",
            )
        for warning in self.task_queue.load_warnings:
            self._append_log(warning, "warning")

    def _build_content_http_client(
        self,
        source_id: str,
        segments: int,
        logger,
    ) -> HttpClient:
        key = str(self._config.get("curseforge_api_key", "")).strip()
        try:
            return get_content_source(
                source_id or "modrinth",
                api_key=key,
                logger=logger,
                segments=segments,
            ).client  # type: ignore[attr-defined]
        except LauncherError:
            return HttpClient(
                CONTENT_HOSTS,
                strict_redirects=False,
                timeout=20.0,
                retries=1,
                segments=segments,
                logger=logger,
            )

    def _build_queue_runner(
        self,
        kind: str,
        spec: dict,
        *,
        client=None,
        archive_plan=None,
    ):
        """Construct a validated queue runner from a persistable JSON spec."""
        if kind == "install":
            data = validate_install_spec(spec)
            source = get_source(data["source_id"])
            java_path = Path(data["java_path"]) if data["java_path"] else None

            def install_runner(context):
                root = ensure_game_root(Path(data["game_root"]))
                http_client = HttpClient(
                    loader_allowed_hosts(source),
                    strict_redirects=False,
                    timeout=20.0,
                    retries=1,
                    segments=data["segments"],
                    logger=lambda message: context.log(message, "muted"),
                )
                outcome = install_selected(
                    root,
                    source,
                    data["version_id"],
                    loader=data["loader"],
                    loader_version=data["loader_version"],
                    loader_channel=data["loader_channel"],
                    java_path=java_path,
                    client=http_client,
                    logger=lambda message, level="info": context.log(message, level),
                    progress=lambda progress: context.update(
                        done_bytes=progress.done_bytes,
                        total_bytes=progress.total_bytes,
                        files_done=progress.done_files,
                        files_total=progress.total_files,
                        message=progress.current or progress.label,
                    ),
                    cancel=context.cancel,
                    pause=context.pause,
                    deep=data["deep"],
                    workers=data["workers"],
                )
                healthy = bool(outcome.healthy)
                self._post("queue_install_done", outcome.plan.version_id, healthy)
                prefix = "安装完成" if healthy else "安装结束但校验异常"
                return TaskResult(
                    message=f"{prefix}：{outcome.plan.version_id}",
                    detail=f"{outcome.downloaded_files} 个文件 / "
                    f"{human_size(outcome.downloaded_bytes)}",
                )

            return install_runner

        if kind == "content":
            plan, segments = rebuild_content_plan(spec)

            def content_runner(context):
                http_client = client or self._build_content_http_client(
                    plan.project.source,
                    segments,
                    lambda message: context.log(message, "muted"),
                )
                outcome = install_content(
                    plan,
                    client=http_client,
                    progress=lambda written: context.update(
                        done_bytes=int(written),
                        total_bytes=int(plan.size),
                        message=plan.filename,
                    ),
                    cancel=context.cancel,
                    pause=context.pause,
                    confirmed=True,
                    logger=lambda message: context.log(message, "muted"),
                )
                self._post(
                    "queue_content_done",
                    plan.project.id,
                    str(plan.dest),
                    outcome.message,
                )
                return TaskResult(message=outcome.message, detail=str(plan.dest))

            return content_runner

        if kind == "modpack":
            mode = spec.get("mode") if isinstance(spec, dict) else None
            if mode == "online":
                data = parse_modpack_online_spec(spec)
                source = get_source(data["source_id"])

                def modpack_online_runner(context):
                    http_client = client or self._build_content_http_client(
                        data["project"].source,
                        data["segments"],
                        lambda message: context.log(message, "muted"),
                    )
                    outcome = download_and_install_launchable_modpack(
                        data["project"],
                        data["version"],
                        data["file"],
                        data["game_root"],
                        slug=data["project"].slug,
                        source=source,
                        client=http_client,
                        java_path=data["java_path"],
                        deep=data["deep"],
                        workers=data["workers"],
                        progress=lambda progress: context.update(
                            done_bytes=int(progress.downloaded),
                            total_bytes=int(progress.total),
                            message=str(progress.current or progress.phase),
                        ),
                        cancel=context.cancel,
                        pause=context.pause,
                        logger=lambda message: context.log(message, "muted"),
                    )
                    self._post(
                        "queue_modpack_done",
                        str(outcome.version_id or ""),
                        bool(outcome.launchable),
                        outcome.message,
                    )
                    return TaskResult(
                        message=outcome.message,
                        detail=str(outcome.instance_dir),
                    )

                return modpack_online_runner

            if mode == "archive":
                data = parse_modpack_archive_spec(spec)
                source = get_source(data["source_id"])

                def modpack_archive_runner(context):
                    plan_to_run = archive_plan
                    if plan_to_run is None:
                        index = read_mrpack(data["archive_path"])
                        plan_to_run = build_instance_plan(
                            index,
                            data["game_root"],
                            overwrite=data["overwrite"],
                            launch=data["launch"],
                        )
                    http_client = client or self._build_content_http_client(
                        "modrinth",
                        data["segments"],
                        lambda message: context.log(message, "muted"),
                    )
                    cf_key = str(self._config.get("curseforge_api_key", "")).strip()
                    outcome = install_instance(
                        plan_to_run,
                        confirmed=True,
                        source=source,
                        client=http_client,
                        java_path=data["java_path"],
                        deep=data["deep"],
                        workers=data["workers"],
                        progress=lambda progress: context.update(
                            done_bytes=int(progress.downloaded),
                            total_bytes=int(progress.total),
                            message=str(progress.current or progress.phase),
                        ),
                        cancel=context.cancel,
                        pause=context.pause,
                        logger=lambda message: context.log(message, "muted"),
                        curseforge_api_key=cf_key,
                    )
                    self._post(
                        "queue_modpack_done",
                        str(outcome.version_id or ""),
                        bool(outcome.launchable),
                        outcome.message,
                    )
                    return TaskResult(
                        message=outcome.message,
                        detail=str(outcome.instance_dir),
                    )

                return modpack_archive_runner

        raise ValueError(f"不支持的队列任务类型：{kind}")

    def _dl_enqueue_install(self) -> None:
        if self._closing or self._dl_busy:
            return
        remote = self._dl_selected_remote()
        root = self._dl_set_root()
        if remote is None or root is None:
            messagebox.showwarning("还没有选择版本", "请先选择要安装的游戏版本。", parent=self)
            return
        loader = self._dl_loader_key()
        build = self._dl_selected_build()
        if loader != "vanilla" and build is None:
            messagebox.showwarning(
                "还没有选择加载器版本",
                "请选择加载器版本，或等待版本列表加载完成。",
                parent=self,
            )
            return
        if loader in ("forge", "neoforge"):
            loader_name = "Forge" if loader == "forge" else "NeoForge"
            proceed = messagebox.askyesno(
                f"{loader_name} 安装确认",
                f"{loader_name} 安装需要运行官方 {loader_name} 安装器，"
                "这会执行安装器内的官方代码。\n\n"
                "启动器会先通过所选下载源预取依赖并校验安装器；"
                "NeoForge 镜像可能没有官方 SHA-1，此时会做结构校验并在日志中提示。\n\n"
                "是否继续？",
                parent=self,
            )
            if not proceed:
                return
        source = source_by_label(self.dl_source_var.get())
        java_text = self.java_var.get().strip()
        java_path = Path(java_text) if java_text else None
        threads = self._threads_value()
        segments = self._segments_value()
        deep = bool(self.deep_verify_var.get())
        channel = self._dl_channel_key()
        loader_version = build.version if build is not None else None
        title = f"安装 {remote.id}"
        if build is not None:
            title += f" / {build.label}"
        detail = str(root.root)
        spec = install_task_spec(
            game_root=root.root,
            source_id=source.id,
            version_id=remote.id,
            loader=loader,
            loader_version=loader_version,
            loader_channel=channel,
            java_path=java_path,
            deep=deep,
            workers=threads,
            segments=segments,
        )
        runner = self._build_queue_runner("install", spec)
        self.task_queue.add("install", title, detail, runner, spec=spec)
        self._append_log(f"已加入下载队列：{title}", "info")
        self.dl_status_var.set("已加入下载队列；可在左侧“下载队列”页查看进度")

    def enqueue_content_install(
        self,
        plan,
        *,
        client=None,
        title: str = "",
        detail: str = "",
    ) -> None:
        """Queue a single content/mod download prepared by the content tab."""
        if self._closing:
            return
        task_title = title or f"下载 {plan.filename}"
        task_detail = detail or str(plan.dest)
        spec = content_task_spec(plan, segments=self._segments_value())
        runner = self._build_queue_runner("content", spec, client=client)
        self.task_queue.add("content", task_title, task_detail, runner, spec=spec)
        self._append_log(f"已加入下载队列：{task_title}", "info")

    def enqueue_modpack_install(
        self,
        project,
        version,
        file,
        game_root,
        *,
        source,
        client,
        java_path=None,
        deep: bool = True,
        workers: int = 6,
    ) -> None:
        if self._closing:
            return
        task_title = f"安装整合包 {project.title} / {version.version_number}"
        spec = modpack_online_task_spec(
            project,
            version,
            file,
            game_root,
            source_id=source.id,
            java_path=java_path,
            deep=deep,
            workers=workers,
            segments=self._segments_value(),
        )
        runner = self._build_queue_runner("modpack", spec, client=client)
        self.task_queue.add("modpack", task_title, str(game_root), runner, spec=spec)
        self._append_log(f"已加入下载队列：{task_title}", "info")

    def enqueue_archive_install(
        self,
        plan,
        *,
        source,
        client,
        java_path=None,
        deep: bool = True,
        workers: int = 6,
    ) -> None:
        if self._closing:
            return
        task_title = f"安装本地整合包 {plan.index.name} {plan.index.version_id}"
        spec = modpack_archive_task_spec(
            plan,
            source_id=source.id,
            java_path=java_path,
            deep=deep,
            workers=workers,
            segments=self._segments_value(),
        )
        runner = self._build_queue_runner(
            "modpack", spec, client=client, archive_plan=plan
        )
        self.task_queue.add(
            "modpack", task_title, str(plan.game_dir), runner, spec=spec
        )
        self._append_log(f"已加入下载队列：{task_title}", "info")

    def _event_queue_install_done(self, version_id: str, healthy: bool) -> None:
        if self._closing:
            return
        tag = "success" if healthy else "warning"
        self._append_log(
            f"队列安装完成：{version_id}"
            + ("" if healthy else "（仍有文件未通过校验）"),
            tag,
        )
        if healthy and self.root_info is not None:
            self._preferred_version = version_id
            self._load_game_dir(str(self.root_info.root))
            self._dl_refresh_tree()

    def _event_queue_content_done(
        self, project_id: str, dest: str, message: str
    ) -> None:
        if self._closing:
            return
        self._append_log(f"队列内容下载完成：{message}", "success")
        try:
            self.content_page.refresh_context()
        except Exception:  # noqa: BLE001 - the tab may be closing
            pass

    def _event_queue_modpack_done(
        self, version_id: str, launchable: bool, message: str
    ) -> None:
        if self._closing:
            return
        self._append_log(
            f"队列整合包安装完成：{message}",
            "success" if launchable else "warning",
        )
        if self.root_info is not None:
            if version_id:
                self._preferred_version = version_id
            self._load_game_dir(str(self.root_info.root))
            self._dl_refresh_tree()

