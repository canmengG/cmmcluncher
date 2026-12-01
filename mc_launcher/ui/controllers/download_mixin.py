"""Download-tab controller mixin for LauncherApp."""

from __future__ import annotations

import threading
from pathlib import Path
from tkinter import filedialog, messagebox


from ...core.errors import LauncherError
from ...core.install import (
    Progress,
    build_local_plan,
    build_plan_from_detail,
    format_verify_report,
    verify_plan,
)
from ...core.loaders import (
    LoaderBuild,
    build_fabric_plan,
    fetch_fabric_loaders,
    fetch_neoforge_builds,
    fetch_quilt_loaders,
    forge_builds,
    install_selected,
    load_forge_catalog,
    select_loader_builds,
    selected_game_detail,
)
from ...core.manifest import (
    KIND_LABELS,
    Manifest,
    RemoteVersion,
    filter_versions,
    load_manifest,
)
from ...core.mirrors import (
    loader_allowed_hosts,
    source_by_label,
    source_labels,
)
from ...core.models import (
    GameRoot,
)
from ...core.net import (
    CancelledError,
    HttpClient,
    PauseToken,
    format_eta,
    format_speed,
    human_size,
)
from ...core.paths import (
    ensure_game_root,
)
from ..theme import (
    ACCENT,
    BLUE,
    MUTED,
    RED,
    YELLOW,
)


class DownloadControllerMixin:
    """Version manifest, loader builds, verify, and direct download handlers."""

    # ------------------------------------------------------------------

    def _dl_kind_key(self) -> str:
        label = self.dl_kind_var.get()
        for key, value in KIND_LABELS.items():
            if value == label:
                return key
        return "release"

    def _dl_loader_key(self) -> str:
        label = self.dl_loader_var.get()
        if label.startswith("Fabric"):
            return "fabric"
        if label.startswith("Forge"):
            return "forge"
        if label.startswith("NeoForge"):
            return "neoforge"
        if label.startswith("Quilt"):
            return "quilt"
        return "vanilla"

    def _dl_channel_key(self) -> str:
        label = self.dl_channel_var.get()
        if label.startswith("最新"):
            return "latest"
        if label.startswith("全部"):
            return "all"
        return "stable"

    def _threads_value(self) -> int:
        try:
            value = int(str(self.threads_var.get()).strip())
        except (TypeError, ValueError):
            value = 6
        return max(1, min(12, value))

    def _segments_value(self) -> int:
        try:
            value = int(str(self.segments_var.get()).strip())
        except (TypeError, ValueError):
            value = 4
        return max(0, min(16, value))



    def _update_dl_source_hint(self) -> None:
        if not hasattr(self, "dl_source_combo"):
            return
        source = source_by_label(self.dl_source_var.get())
        self.dl_source_hint_var.set(f"当前源：{source.description}")
        values = [label for _id, label in source_labels()] or [""]
        self.dl_source_combo.configure(values=values)

    def _dl_set_root(self, root: GameRoot | None = None) -> GameRoot | None:
        if root is None:
            text = self.game_dir_var.get().strip().strip('"')
            if not text:
                messagebox.showwarning(
                    "还没有选择目录",
                    "请选择要安装 Minecraft 的目录（可以是空文件夹）。",
                    parent=self,
                )
                return None
            try:
                root = ensure_game_root(text)
            except LauncherError as exc:
                messagebox.showerror("目录不可用", str(exc), parent=self)
                return None
        self.root_info = root
        self.game_dir_var.set(str(root.root))
        return root

    def _dl_browse_dir(self) -> None:
        initial = self.game_dir_var.get().strip()
        if not initial or not Path(initial).exists():
            initial = str(Path.home())
        selected = filedialog.askdirectory(
            title="选择 Minecraft 安装目录（可为空文件夹）",
            initialdir=initial,
            mustexist=True,
        )
        if not selected:
            return
        try:
            root = ensure_game_root(selected)
        except LauncherError as exc:
            messagebox.showerror("目录不可用", str(exc), parent=self)
            return
        root = self._dl_set_root(root)
        if root is not None:
            self._append_log(f"下载目录：{root.root}", "info")
            self._dl_refresh_tree()

    def _dl_on_source_change(self, _event=None) -> None:
        self._update_dl_source_hint()
        self._dl_load_remote()

    def _dl_load_remote(self) -> None:
        root = self._dl_set_root()
        if root is None or self._dl_busy:
            return
        source = source_by_label(self.dl_source_var.get())
        self._dl_generation += 1
        generation = self._dl_generation
        self._dl_set_busy(True, "正在获取远程版本列表…")
        self._append_dl_log(f"下载源：{source.name}", "info")
        self._append_dl_log(f"安装目录：{root.root}", "muted")

        def worker() -> None:
            try:
                client = HttpClient(
                    source.allowed_hosts,
                    strict_redirects=source.strict_redirects,
                    timeout=10.0,
                    retries=1,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                manifest = load_manifest(
                    source,
                    client=client,
                    force=True,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                self._post("dl_manifest", generation, manifest)
            except Exception as exc:  # noqa: BLE001
                self._post("dl_error", generation, str(exc))

        threading.Thread(target=worker, daemon=True, name="remote-manifest").start()

    def _event_dl_manifest(self, generation: int, manifest: Manifest) -> None:
        if generation != self._dl_generation or self._closing:
            return
        self._remote_manifest = manifest
        self._remote_versions = manifest.versions
        self._dl_set_busy(False, "远程版本列表已加载")
        self._append_dl_log(
            f"获取到 {len(manifest.versions)} 个版本（最新正式版 "
            f"{manifest.latest_release or '-'}，最新快照 {manifest.latest_snapshot or '-'}）。",
            "success",
        )
        if manifest.from_cache:
            self._append_dl_log("当前使用本地缓存的版本清单。", "warning")
        self._dl_refresh_tree(select_default=True)
        if self._dl_selected_version_id() is None:
            self._dl_on_loader_change()

    def _dl_refresh_tree(self, select_default: bool = False) -> None:
        if not hasattr(self, "dl_tree"):
            return
        previous = self._dl_selected_version_id()
        self.dl_tree.delete(*self.dl_tree.get_children())
        kind = self._dl_kind_key()
        versions = filter_versions(self._remote_versions, kind)
        needle = self.dl_filter_var.get().strip().lower()
        if needle:
            versions = [item for item in versions if needle in item.id.lower()]
        self.dl_version_hint_var.set(
            f"{len(versions)} 个版本 · {KIND_LABELS.get(kind, kind)}"
        )
        installed_dir = self.root_info.versions_dir if self.root_info else None
        for version in versions:
            installed = bool(
                installed_dir
                and (installed_dir / version.id / f"{version.id}.json").is_file()
            )
            self.dl_tree.insert(
                "",
                "end",
                iid=version.id,
                values=(
                    version.id,
                    version.type_label,
                    version.date_text,
                    "已安装" if installed else "—",
                ),
                tags=("installed" if installed else "notinstalled",),
            )
        chosen = previous
        if chosen is None or not self.dl_tree.exists(chosen):
            chosen = None
            if select_default:
                preferred = (
                    self._remote_manifest.latest_release
                    if self._remote_manifest
                    else ""
                )
                if preferred and self.dl_tree.exists(preferred):
                    chosen = preferred
            if chosen is None and versions:
                chosen = versions[0].id
        if chosen is not None and self.dl_tree.exists(chosen):
            self.dl_tree.selection_set(chosen)
            self.dl_tree.focus(chosen)
            self.dl_tree.see(chosen)
            self._dl_on_version_select()
        elif not versions:
            self.dl_detail_var.set("没有匹配的版本")
            self.dl_status_var.set("没有匹配的版本")
            self._dl_clear_loader_builds()

    def _dl_selected_version_id(self) -> str | None:
        if not hasattr(self, "dl_tree"):
            return None
        selection = self.dl_tree.selection()
        return selection[0] if selection else None

    def _dl_selected_remote(self) -> RemoteVersion | None:
        version_id = self._dl_selected_version_id()
        if version_id is None:
            return None
        return next(
            (item for item in self._remote_versions if item.id == version_id), None
        )

    def _dl_on_version_select(self, _event=None) -> None:
        remote = self._dl_selected_remote()
        if remote is None:
            return
        self._dl_expected_version_id = remote.id
        installed = (
            self.root_info is not None
            and (self.root_info.versions_dir / remote.id / f"{remote.id}.json").is_file()
        )
        self.dl_detail_var.set(
            f"{remote.id} · {remote.type_label} · {remote.date_text} · "
            f"{'已安装' if installed else '未安装'}"
        )
        self._dl_on_loader_change()

    def _dl_clear_loader_builds(self) -> None:
        self._loader_builds = []
        self.dl_loader_version_combo.configure(values=[""], state="disabled")
        self.dl_loader_version_var.set("")
        self.dl_loader_hint_var.set("")

    def _dl_on_loader_change(self, _event=None) -> None:
        loader = self._dl_loader_key()
        if loader == "vanilla":
            self._dl_clear_loader_builds()
            self.dl_channel_combo.configure(state="disabled")
            self.dl_loader_hint_var.set("安装/补全所选原版游戏文件。")
            self._dl_update_expected()
            return
        self.dl_channel_combo.configure(state="readonly")
        self._dl_load_loader_versions(loader)

    def _dl_on_channel_change(self, _event=None) -> None:
        self._dl_populate_loader_versions()

    def _dl_load_loader_versions(self, loader: str) -> None:
        remote = self._dl_selected_remote()
        if remote is None or self.root_info is None:
            return
        source = source_by_label(self.dl_source_var.get())
        self._dl_generation += 1
        generation = self._dl_generation
        game_version = remote.id
        self.dl_loader_hint_var.set(f"正在获取 {loader} 版本列表…")
        self.dl_loader_version_combo.configure(values=[""], state="disabled")
        self.dl_loader_version_var.set("")

        def worker() -> None:
            try:
                client = HttpClient(
                    source.allowed_hosts,
                    strict_redirects=source.strict_redirects,
                    timeout=15.0,
                    retries=1,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                if loader == "fabric":
                    builds = fetch_fabric_loaders(
                        source,
                        game_version,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                elif loader == "quilt":
                    builds = fetch_quilt_loaders(
                        source,
                        game_version,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                elif loader == "neoforge":
                    builds = fetch_neoforge_builds(
                        source,
                        game_version,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                else:
                    catalog = load_forge_catalog(
                        source,
                        client=client,
                        logger=lambda message, level="muted": self._post(
                            "dl_log", message, level
                        ),
                    )
                    builds = forge_builds(catalog, game_version, "all")
                self._post("dl_builds", generation, loader, game_version, builds)
            except Exception as exc:  # noqa: BLE001
                self._post("dl_loader_error", generation, str(exc))

        threading.Thread(target=worker, daemon=True, name="loader-versions").start()

    def _event_dl_builds(
        self,
        generation: int,
        loader: str,
        game_version: str,
        builds: list[LoaderBuild],
    ) -> None:
        if generation != self._dl_generation or self._closing:
            return
        if self._dl_loader_key() != loader:
            return
        self._loader_builds = builds
        self._dl_populate_loader_versions()

    def _event_dl_loader_error(self, generation: int, message: str) -> None:
        if generation != self._dl_generation or self._closing:
            return
        self._dl_clear_loader_builds()
        self.dl_loader_hint_var.set(f"获取加载器版本失败：{message}")
        self._append_dl_log(message, "error")

    def _dl_populate_loader_versions(self) -> None:
        loader = self._dl_loader_key()
        if loader == "vanilla":
            return
        channel = self._dl_channel_key()
        builds = self._loader_builds
        filtered = select_loader_builds(builds, channel)
        builds = filtered or builds[:1]
        labels = [item.label for item in builds]
        self.dl_loader_version_combo.configure(
            values=labels or [""],
            state="readonly" if labels else "disabled",
        )
        if labels:
            self.dl_loader_version_var.set(labels[0])
            self.dl_loader_hint_var.set(
                f"{len(builds)} 个 {loader.title()} 版本可用于 "
                f"{self._dl_selected_remote().id if self._dl_selected_remote() else ''}"
            )
        else:
            self.dl_loader_version_var.set("")
            self.dl_loader_hint_var.set("该游戏版本没有匹配的加载器版本。")
        self._dl_update_expected()

    def _dl_selected_build(self) -> LoaderBuild | None:
        label = self.dl_loader_version_var.get()
        if not label:
            return None
        return next((item for item in self._loader_builds if item.label == label), None)

    def _dl_update_expected(self) -> None:
        loader = self._dl_loader_key()
        remote = self._dl_selected_remote()
        if remote is None:
            return
        if loader == "vanilla":
            self._dl_expected_version_id = remote.id
        else:
            build = self._dl_selected_build()
            self._dl_expected_version_id = build.version_id if build is not None else ""
        self.dl_loader_hint_var.set(
            "目标版本目录："
            + (
                f"versions/{self._dl_expected_version_id}"
                if self._dl_expected_version_id
                else "—"
            )
        )

    def _dl_verify(self) -> None:
        if self._dl_busy:
            return
        remote = self._dl_selected_remote()
        root = self._dl_set_root()
        if remote is None or root is None:
            messagebox.showwarning("还没有选择版本", "请先选择要检查的游戏版本。", parent=self)
            return
        source = source_by_label(self.dl_source_var.get())
        loader = self._dl_loader_key()
        build = self._dl_selected_build()
        self._dl_operation = "verify"
        self._dl_expected_version_id = (
            build.version_id if build is not None else remote.id
        )
        self._dl_set_busy(True, "正在检查文件完整性…")
        self._append_dl_log(
            f"检查完整性：{self._dl_expected_version_id}（"
            f"{'深度 SHA-1' if self.deep_verify_var.get() else '快速大小检查'}）",
            "info",
        )

        def worker() -> None:
            try:
                client = HttpClient(
                    source.allowed_hosts,
                    strict_redirects=source.strict_redirects,
                    timeout=15.0,
                    retries=1,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                try:
                    if loader == "fabric" and build is not None:
                        detail = selected_game_detail(
                            source, remote.id, client=client
                        )
                        plan = build_fabric_plan(
                            root,
                            source,
                            detail,
                            build,
                            client=client,
                            logger=lambda message, level="info": self._post(
                                "dl_log", message, level
                            ),
                        )
                    elif loader == "vanilla":
                        detail = selected_game_detail(
                            source, remote.id, client=client
                        )
                        plan = build_plan_from_detail(
                            root,
                            source,
                            detail,
                            client=client,
                            logger=lambda message, level="info": self._post(
                                "dl_log", message, level
                            ),
                        )
                    else:
                        plan = build_local_plan(
                            root, self._dl_expected_version_id, source
                        )
                except Exception as remote_exc:  # noqa: BLE001
                    installed = (
                        root.versions_dir
                        / self._dl_expected_version_id
                        / f"{self._dl_expected_version_id}.json"
                    ).is_file()
                    if not installed:
                        raise
                    self._post(
                        "dl_log",
                        f"远程元数据不可用，改用本地已安装文件检查：{remote_exc}",
                        "warning",
                    )
                    plan = build_local_plan(
                        root, self._dl_expected_version_id, source
                    )
                report = verify_plan(
                    plan,
                    deep=bool(self.deep_verify_var.get()),
                    progress=lambda progress: self._post("dl_progress", progress),
                )
                self._post("dl_verified", plan, report)
            except Exception as exc:  # noqa: BLE001
                self._post("dl_error", 0, str(exc))

        threading.Thread(target=worker, daemon=True, name="verify-worker").start()

    def _dl_install(self) -> None:
        if self._dl_busy:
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
                "请选择 Fabric/Forge 版本，或等待版本列表加载完成。",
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
        self._dl_operation = "install"
        self._dl_expected_version_id = (
            build.version_id if build is not None else remote.id
        )
        self._dl_cancel = threading.Event()
        self._dl_pause = PauseToken()
        self._dl_set_busy(True, "正在准备下载…")
        self.dl_progress.set(0)
        self._append_dl_log(
            f"开始安装：Minecraft {remote.id} / {loader}"
            + (f" / {build.version}" if build is not None else ""),
            "info",
        )
        self._append_dl_log(f"下载源：{source.name} · 目录：{root.root}", "muted")
        self._append_dl_log(
            f"文件并发：{self._threads_value()} · 大文件分段：{self._segments_value()}"
            "（分段仅用于 ≥8 MB 且支持 Range 的文件）",
            "muted",
        )
        java_text = self.java_var.get().strip()
        java_path = Path(java_text) if java_text else None
        cancel = self._dl_cancel
        pause = self._dl_pause
        threads = self._threads_value()
        segments = self._segments_value()

        def worker() -> None:
            try:
                client = HttpClient(
                    loader_allowed_hosts(source),
                    strict_redirects=False,
                    timeout=20.0,
                    retries=1,
                    segments=segments,
                    logger=lambda message: self._post("dl_log", message, "muted"),
                )
                outcome = install_selected(
                    root,
                    source,
                    remote.id,
                    loader=loader,
                    loader_version=build.version if build is not None else None,
                    loader_channel=self._dl_channel_key(),
                    java_path=java_path,
                    client=client,
                    logger=lambda message, level="info": self._post(
                        "dl_log", message, level
                    ),
                    progress=lambda progress: self._post("dl_progress", progress),
                    cancel=cancel,
                    pause=pause,
                    deep=bool(self.deep_verify_var.get()),
                    workers=threads,
                )
                self._post("dl_installed", outcome)
            except CancelledError:
                self._post("dl_cancelled")
            except Exception as exc:  # noqa: BLE001
                self._post("dl_error", 0, str(exc))

        threading.Thread(target=worker, daemon=True, name="install-worker").start()

    def _dl_cancel_operation(self) -> None:
        if self._dl_cancel is not None:
            self._dl_cancel.set()
            self.dl_status_var.set("正在取消…")
            self.dl_cancel_button.configure(state="disabled")
            self.dl_pause_button.configure(state="disabled")

    def _dl_toggle_pause(self) -> None:
        if self._dl_pause is None:
            return
        paused = self._dl_pause.toggle()
        self.dl_pause_button.configure(text="继续" if paused else "暂停")
        if paused:
            self.dl_status_var.set("已暂停；点击“继续”恢复下载")
            self._append_dl_log("下载已暂停，未完成分片会保留。", "warning")
        else:
            self.dl_status_var.set("正在继续下载…")
            self._append_dl_log("继续下载。", "info")

    def _dl_set_busy(self, busy: bool, text: str | None = None) -> None:
        self._dl_busy = busy
        state = "disabled" if busy else "normal"
        for widget in (
            self.dl_browse_button,
            self.dl_refresh_button,
            self.dl_verify_button,
            self.dl_install_button,
            self.enqueue_button,
            self.cache_button,
            self.threads_spin,
            self.segments_spin,
            self.manage_versions_button,
        ):
            widget.configure(state=state)
        self.dl_source_combo.configure(state="disabled" if busy else "readonly")
        self.dl_kind_combo.configure(state="disabled" if busy else "readonly")
        self.dl_loader_combo.configure(state="disabled" if busy else "readonly")
        if busy:
            self.dl_channel_combo.configure(state="disabled")
            self.dl_loader_version_combo.configure(state="disabled")
            self.dl_cancel_button.configure(
                state="normal" if self._dl_operation == "install" else "disabled"
            )
            self.dl_pause_button.configure(
                state="normal" if self._dl_operation == "install" else "disabled"
            )
        else:
            self._dl_cancel = None
            self._dl_pause = None
            self.dl_cancel_button.configure(state="disabled")
            self.dl_pause_button.configure(state="disabled", text="暂停")
            self._dl_on_loader_change_safe()
        if text:
            self.dl_status_var.set(text)
            self.dl_status_label.configure(text_color=MUTED if not busy else BLUE)
        if hasattr(self, "launch_button"):
            if busy:
                self.launch_button.configure(state="disabled")
            elif not self._busy and self.process is None:
                self.launch_button.configure(state="normal")

    def _dl_on_loader_change_safe(self) -> None:
        """Restore loader controls after an operation without network I/O."""
        if self._dl_loader_key() != "vanilla":
            self.dl_channel_combo.configure(state="readonly")
            if self._loader_builds:
                self.dl_loader_version_combo.configure(state="readonly")
        else:
            self.dl_channel_combo.configure(state="disabled")

    def _event_dl_progress(self, progress: Progress) -> None:
        if self._closing:
            return
        current = progress.current or progress.label
        if progress.phase.startswith("verify"):
            self.dl_status_var.set(
                f"检查文件 {progress.done_files}/{progress.total_files} · "
                f"{current[:60]}"
            )
        elif progress.phase == "download":
            speed_txt = format_speed(progress.speed_bps)
            if speed_txt == "—":
                speed_txt = progress.label or "0 B/s"
            eta_txt = format_eta(progress.eta_seconds)
            eta_part = f" · 剩 {eta_txt}" if eta_txt != "—" else ""
            if progress.total_bytes:
                percent = min(
                    100.0, progress.done_bytes * 100.0 / progress.total_bytes
                )
                self.dl_progress.set(
                    max(0.0, min(1.0, progress.done_bytes / progress.total_bytes))
                )
                self.dl_status_var.set(
                    f"下载 {percent:.1f}% · {progress.done_files}/{progress.total_files} · "
                    f"{speed_txt}{eta_part} · {current[:48]}"
                )
            else:
                self.dl_status_var.set(
                    f"下载 {progress.done_files}/{progress.total_files} · "
                    f"{speed_txt} · {current[:48]}"
                )
        else:
            self.dl_status_var.set(
                f"{progress.phase} {progress.done_files}/{progress.total_files} · "
                f"{current[:50]}"
            )

    def _event_dl_verified(self, plan, report) -> None:
        if self._closing:
            return
        self._dl_set_busy(False, "检查完成")
        self.dl_progress.set(1.0 if report.healthy else 0.0)
        self._append_dl_log(
            format_verify_report(report), "success" if report.healthy else "warning"
        )
        if report.healthy:
            self.dl_status_var.set("文件完整，无需补全")
            self.dl_status_label.configure(text_color=ACCENT)
            messagebox.showinfo(
                "完整性检查",
                f"版本 {plan.version_id} 的文件完整。\n\n"
                f"检查 {report.total} 个文件，健康 {report.ok} 个。",
                parent=self,
            )
        else:
            self.dl_status_var.set(
                f"缺少/损坏 {len(report.problematic)} 个文件，可点击“下载 / 补全”"
            )
            self.dl_status_label.configure(text_color=YELLOW)
            messagebox.showwarning(
                "发现缺失或损坏",
                f"版本 {plan.version_id} 需要补全。\n\n"
                f"缺失 {len(report.missing)} 个，损坏 {len(report.corrupt)} 个。\n"
                "点击“下载 / 补全”可自动修复。",
                parent=self,
            )

    def _event_dl_installed(self, outcome) -> None:
        if self._closing:
            return
        self._dl_set_busy(False, "安装完成")
        self.dl_progress.set(1.0)
        self.dl_status_label.configure(text_color=ACCENT)
        self._append_dl_log(
            format_verify_report(outcome.verify),
            "success" if outcome.healthy else "error",
        )
        if outcome.warnings:
            for warning in outcome.warnings:
                self._append_dl_log(warning, "muted")
        version_id = outcome.plan.version_id
        self._append_dl_log(
            f"安装结束：{version_id}，下载 {outcome.downloaded_files} 个文件，"
            f"{human_size(outcome.downloaded_bytes)}；"
            f"跳过 {outcome.skipped_files} 个已完整文件。",
            "success" if outcome.healthy else "warning",
        )
        if outcome.healthy:
            messagebox.showinfo(
                "安装完成",
                f"版本 {version_id} 已安装并通过校验。\n\n"
                f"下载 {outcome.downloaded_files} 个文件，"
                f"{human_size(outcome.downloaded_bytes)}。",
                parent=self,
            )
            self._preferred_version = version_id
            self._load_game_dir(str(self.root_info.root))
            self._dl_refresh_tree()
        else:
            messagebox.showwarning(
                "安装后仍有异常",
                f"版本 {version_id} 安装后仍有文件未通过校验。\n"
                "请查看运行日志，必要时重试。",
                parent=self,
            )

    def _event_dl_cancelled(self) -> None:
        if self._closing:
            return
        self._dl_set_busy(False, "已取消")
        self.dl_status_label.configure(text_color=YELLOW)
        self._append_dl_log(
            "操作已取消；本次下载的文件和未完成分片已删除。", "warning"
        )

    def _event_dl_error(self, generation: int, message: str) -> None:
        if self._closing:
            return
        if generation and generation != self._dl_generation:
            return
        self._dl_set_busy(False, "操作失败")
        self.dl_status_label.configure(text_color=RED)
        self._append_dl_log(message, "error")
        self._show_error_dialog("下载 / 安装失败", message)

    def _event_dl_log(self, message: str, level: str) -> None:
        if self._closing:
            return
        tag = (
            level
            if level in ("info", "muted", "success", "warning", "error", "command", "game")
            else "info"
        )
        self._append_dl_log(message, tag)

    def _append_dl_log(self, message: str, tag: str = "info") -> None:
        self._append_log(message, tag)

    def _clear_dl_log(self) -> None:
        self._clear_log()

