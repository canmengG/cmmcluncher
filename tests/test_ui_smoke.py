"""Smoke tests for the CustomTkinter UI shell, theme persistence, queue restore, and dialogs."""

from __future__ import annotations

import ast
import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mc_launcher.core.cache import CATEGORY_ORDER
from mc_launcher.core.content import (
    ContentFile,
    ContentProject,
    ContentSearchResult,
    ContentVersion,
    DependencyResolutionResult,
    ResolvedDependency,
    build_content_plan,
)
from mc_launcher.core.content.models import ContentDependency
from mc_launcher.core.diagnostics import diagnose_crash
from mc_launcher.core.memory import MemoryOptimizationResult, SystemMemoryInfo
from mc_launcher.core.mirrors import DEFAULT_SOURCE_ID
from mc_launcher.core.models import JavaRuntime, LaunchPlan
from mc_launcher.core.paths import ensure_game_root
from mc_launcher.core.profiles import profile_path
from mc_launcher.core.taskqueue import (
    TaskQueue,
    install_task_spec,
    queue_state_path,
)
from mc_launcher.core.updates import ENV_DISABLE_UPDATE_CHECK, ReleaseInfo, UpdateCheckResult
from mc_launcher.core.version import list_versions
from mc_launcher.ui.dialogs import (
    CacheDialog,
    CrashDiagnosticsDialog,
    DependencyInstallDialog,
    JavaRuntimeDialog,
    MicrosoftLoginDialog,
    UpdateDialog,
    VersionManagerDialog,
    VersionProfileDialog,
)
from mc_launcher.ui.window import LauncherApp


class LauncherUiSmokeTests(unittest.TestCase):
    def _create_temp_minecraft(self, base: Path) -> Path:
        root = base / ".minecraft"
        ensure_game_root(root)
        version_dir = root / "versions" / "1.20.1"
        version_dir.mkdir(parents=True, exist_ok=True)
        (version_dir / "1.20.1.json").write_text(
            json.dumps(
                {
                    "id": "1.20.1",
                    "type": "release",
                    "mainClass": "net.minecraft.client.main.Main",
                    "javaVersion": {"majorVersion": 17},
                }
            ),
            encoding="utf-8",
        )
        (version_dir / "1.20.1.jar").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        return root

    def _run_with_isolated_env(self, tmpdir: Path, preconfigure: dict | None = None):
        appdata = tmpdir / "appdata"
        appdata.mkdir(parents=True, exist_ok=True)
        cfg_dir = appdata / "MinecraftLauncher"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        if preconfigure is not None:
            (cfg_dir / "config.json").write_text(
                json.dumps(preconfigure, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return mock.patch.dict(
            os.environ,
            {"APPDATA": str(appdata), ENV_DISABLE_UPDATE_CHECK: "1"},
        )

    def _destroy_app(self, app: LauncherApp) -> None:
        app._closing = True
        try:
            app.task_queue.stop(timeout=2.0, preserve_pending=True)
        except Exception:
            pass
        try:
            app.content_page.shutdown()
        except Exception:
            pass
        try:
            for after_id in app.tk.splitlist(app.tk.call("after", "info")):
                try:
                    app.after_cancel(after_id)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            app.destroy()
        except Exception:
            pass

    def test_sidebar_navigation_theme_persistence_and_log_drawer(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            with self._run_with_isolated_env(
                tmp,
                {
                    "game_dir": str(mc_root),
                    "appearance_mode": "dark",
                    "download_loader": "NeoForge",
                },
            ):
                app = LauncherApp()
                try:
                    app.withdraw()
                    app.update()

                    # Verify fixed NeoForge/Quilt loader restoration and default collapsed drawer
                    self.assertEqual(app.dl_loader_var.get(), "NeoForge")
                    self.assertFalse(app._log_expanded)

                    # Switch across all 5 sidebar pages
                    for page in ("download", "content", "queue", "settings", "launch"):
                        app.show_page(page)
                        app.update()
                        self.assertEqual(app._current_page, page)

                    # Switch appearance mode and confirm config persistence
                    app.set_appearance_mode("light", save=True)
                    app.update()
                    self.assertEqual(app.appearance_mode, "light")
                    saved = json.loads(app._config_file().read_text(encoding="utf-8"))
                    self.assertEqual(saved["appearance_mode"], "light")

                    app.set_appearance_mode("system", save=True)
                    app.update()
                    self.assertEqual(app.appearance_mode, "system")

                    # Collapsible log drawer toggle + logging + clear
                    app.toggle_log_drawer(True)
                    app.update()
                    self.assertTrue(app._log_expanded)
                    app._append_log("Smoke test log entry", "info")
                    app.update()
                    self.assertGreaterEqual(app._log_count, 1)
                    self.assertIn("Smoke test log entry", app.log_preview_var.get())

                    app._clear_log()
                    app.update()
                    self.assertEqual(app._log_count, 0)

                    app.toggle_log_drawer(False)
                    app.update()
                    self.assertFalse(app._log_expanded)

                    # ContentPage installed management toggle smoke
                    mods_dir = mc_root / "mods"
                    mods_dir.mkdir(parents=True, exist_ok=True)
                    smoke_mod = mods_dir / "ui-smoke-mod.jar"
                    smoke_mod.write_bytes(b"mod")
                    app.isolation_var.set(False)
                    app.show_page("content")
                    app.content_page.show_mode("已安装管理")
                    app.update()
                    panel = app.content_page.installed_panel
                    rows = panel.tree.get_children()
                    self.assertTrue(rows)
                    panel.tree.selection_set(rows[0])
                    toggled = panel.toggle_selected()
                    app.update()
                    self.assertIsNotNone(toggled)
                    self.assertFalse(toggled.enabled)
                    self.assertTrue((mods_dir / "ui-smoke-mod.jar.disabled").is_file())
                    app.content_page.show_mode("在线浏览")
                    app.update()
                finally:
                    self._destroy_app(app)

    def test_restored_queue_updates_badge_and_queue_page(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            with self._run_with_isolated_env(tmp, {"game_dir": str(mc_root)}):
                state_file = queue_state_path()
                spec = install_task_spec(
                    game_root=mc_root,
                    source_id=DEFAULT_SOURCE_ID,
                    version_id="1.20.1",
                    loader="vanilla",
                )
                def _blocking_runner(ctx):
                    while not ctx.cancel.is_set():
                        ctx.cancel.wait(0.05)

                seed_queue = TaskQueue(max_concurrent=1, state_path=state_file)
                seed_queue.add(
                    "install",
                    "安装 1.20.1",
                    str(mc_root),
                    _blocking_runner,
                    spec=spec,
                )
                seed_queue.stop(timeout=2.0, preserve_pending=True)

                app = LauncherApp()
                try:
                    app.withdraw()
                    app.update()
                    self.assertEqual(app.task_queue.restored_count, 1)
                    self.assertEqual(app.queue_badge_label.cget("text"), "1")
                    app.show_page("queue")
                    app.update()
                    self.assertIn("speed_eta", app.queue_page.tree["columns"])
                    self.assertEqual(
                        str(app.queue_page.resume_all_button.cget("state")),
                        "normal",
                    )
                finally:
                    self._destroy_app(app)

                reloaded = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(len(reloaded.get("tasks", [])), 1)

    def test_all_dialogs_including_version_profile_save(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            summary = list_versions(ensure_game_root(mc_root))[0]
            with (
                self._run_with_isolated_env(tmp, {"game_dir": str(mc_root)}),
                mock.patch.object(JavaRuntimeDialog, "_load_catalog", return_value=None),
            ):
                app = LauncherApp()
                try:
                    app.withdraw()
                    app._load_game_dir(mc_root)
                    app.update()

                    # Unified multithread download setting (1-16, default 8) & UI cleanup assertions
                    self.assertEqual(app._threads_value(), 8)
                    self.assertEqual(app._segments_value(), 4)
                    app.threads_var.set("1")
                    self.assertEqual((app._threads_value(), app._segments_value()), (1, 0))
                    app.threads_var.set("3")
                    self.assertEqual((app._threads_value(), app._segments_value()), (3, 3))
                    app.threads_var.set("20")
                    self.assertEqual((app._threads_value(), app._segments_value()), (16, 4))
                    self.assertFalse(hasattr(app, "segments_spin"))
                    self.assertFalse(hasattr(app, "dl_source_hint_label"))
                    self.assertFalse(hasattr(app.content_page, "hint_var"))
                    self.assertFalse(hasattr(app.content_page, "key_button"))

                    for dlg in (
                        VersionManagerDialog(app),
                        CacheDialog(app),
                        JavaRuntimeDialog(app),
                        MicrosoftLoginDialog(app, initial_client_id="00000000-0000-0000-0000-000000000000"),
                    ):
                        app.update()
                        self.assertTrue(dlg.winfo_exists())
                        if isinstance(dlg, JavaRuntimeDialog):
                            self.assertFalse(hasattr(dlg, "consent_check"))
                        if isinstance(dlg, CacheDialog):
                            self.assertEqual(len(dlg.tree.get_children()), len(CATEGORY_ORDER))
                            self.assertIn("icons", dlg.tree.get_children())
                        if hasattr(dlg, "_on_close"):
                            dlg._on_close()
                        else:
                            dlg.destroy()
                        app.update()

                    app.selected_version = summary
                    prof_dlg = VersionProfileDialog(app, summary=summary)
                    app.update()
                    self.assertTrue(prof_dlg.winfo_exists())
                    prof_dlg.enabled_var.set(True)
                    prof_dlg.override_mem_var.set(True)
                    prof_dlg.memory_var.set("3072")
                    prof_dlg.custom_res_var.set(True)
                    prof_dlg.width_var.set("1280")
                    prof_dlg.height_var.set("720")
                    prof_dlg.server_var.set("mc.example.org:25565")
                    prof_dlg._save()
                    app.update()
                    self.assertTrue(profile_path(summary).is_file())
                    self.assertIn("3072 MB", app.profile_badge_var.get())

                    # Crash diagnostics dialog, auto-crash hook, view switch, and redacted ZIP export
                    self.assertTrue(app.log_diagnose_button.winfo_exists())
                    app._event_game_log("java.lang.OutOfMemoryError: Java heap space")
                    app._event_game_log("--accessToken top_secret_ui_tok_777")
                    plan = LaunchPlan(
                        command=["java"],
                        cwd=mc_root,
                        version_id="1.20.1",
                        game_dir=mc_root,
                        assets_dir=mc_root / "assets",
                        natives_dir=tmp / "natives-nonexistent",
                        java_path=Path("java.exe"),
                    )
                    app._event_game_exit(1, plan)
                    app.update()
                    self.assertIsNotNone(app._crash_dialog)
                    crash_dlg = app._crash_dialog
                    assert isinstance(crash_dlg, CrashDiagnosticsDialog)
                    self.assertTrue(crash_dlg.winfo_exists())
                    self.assertIn("OutOfMemoryError", crash_dlg.report.summary)
                    crash_dlg._on_view_changed("脱敏日志摘录")
                    app.update()
                    crash_dlg._on_view_changed("诊断结论")
                    app.update()
                    bundle_out = app._export_crash_bundle(
                        crash_dlg.report, tmp / "ui-crash.zip"
                    )
                    self.assertTrue(bundle_out.is_file())
                    with zipfile.ZipFile(bundle_out) as zf:
                        self.assertIn("diagnosis.txt", zf.namelist())
                        for arc_name in zf.namelist():
                            self.assertNotIn(
                                "top_secret_ui_tok_777",
                                zf.read(arc_name).decode("utf-8", errors="replace"),
                            )
                    crash_dlg._on_close()
                    app.update()
                    self.assertIsNone(app._crash_dialog)
                finally:
                    self._destroy_app(app)

    def test_core_cli_boundary(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        targets = list((repo_root / "mc_launcher" / "core").rglob("*.py")) + [
            repo_root / "mc_launcher" / "launcher.py"
        ]
        for file_path in targets:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name.startswith(("customtkinter", "PIL")),
                            f"{file_path} imports {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module.startswith(("customtkinter", "PIL")),
                        f"{file_path} imports from {node.module}",
                    )

    def test_content_page_async_thumbnails_and_shutdown(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            icon_file = tmp / "sample_icon.png"
            Image.new("RGBA", (16, 16), (46, 160, 67, 255)).save(icon_file)
            with (
                self._run_with_isolated_env(tmp, {"game_dir": str(mc_root)}),
                mock.patch.object(JavaRuntimeDialog, "_load_catalog", return_value=None),
            ):
                app = LauncherApp()
                try:
                    app.withdraw()
                    app.show_page("content")
                    page = app.content_page
                    page._icon_loader._fetcher = lambda _url, cancel=None: icon_file
                    project = ContentProject(
                        id="proj-1",
                        slug="sodium",
                        title="Sodium",
                        description="Rendering optimization mod",
                        author="jellysquid3",
                        project_type="mod",
                        categories=("optimization",),
                        downloads=123456,
                        follows=9000,
                        date_modified=None,
                        icon_url="https://cdn.modrinth.com/data/AANobbMI/icon.png",
                        page_url="https://modrinth.com/mod/sodium",
                        latest_version="v1",
                        source="modrinth",
                    )
                    with mock.patch.object(page, "_load_versions"):
                        page._search_gen = 1
                        page._on_search_done(
                            1,
                            ContentSearchResult(projects=[project], total=1),
                        )
                        deadline = time.monotonic() + 3.0
                        while time.monotonic() < deadline:
                            app.update()
                            if "p0" not in page._tree_placeholder_iids:
                                break
                            time.sleep(0.02)
                    self.assertIn("p0", page._tree_images)
                    self.assertNotIn("p0", page._tree_placeholder_iids)
                    self.assertIsNotNone(page._detail_icon_image)
                finally:
                    self._destroy_app(app)

    def test_bidirectional_theme_refresh_across_pages_and_dialogs(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            with (
                self._run_with_isolated_env(
                    tmp, {"game_dir": str(mc_root), "appearance_mode": "dark"}
                ),
                mock.patch.object(JavaRuntimeDialog, "_load_catalog", return_value=None),
            ):
                app = LauncherApp()
                dialogs = []
                try:
                    app.withdraw()
                    app._load_game_dir(mc_root)
                    app.update()

                    ver_dlg = VersionManagerDialog(app)
                    cache_dlg = CacheDialog(app)
                    java_dlg = JavaRuntimeDialog(app)
                    crash_report = diagnose_crash(
                        game_dir=mc_root,
                        version_id="1.20.1",
                        exit_code=1,
                        log_lines=["java.lang.OutOfMemoryError: Java heap space"],
                    )
                    crash_dlg = CrashDiagnosticsDialog(app, report=crash_report)
                    app._version_dialog = ver_dlg
                    app._cache_dialog = cache_dlg
                    app._java_dialog = java_dlg
                    app._crash_dialog = crash_dlg
                    dialogs.extend([ver_dlg, cache_dlg, java_dlg, crash_dlg])

                    for mode in ("light", "dark", "light"):
                        app.set_appearance_mode(mode, save=False)
                        for page in ("launch", "download", "content", "queue", "settings"):
                            app.show_page(page)
                            app.update()
                        self.assertEqual(app.appearance_mode, mode)
                        for dlg in dialogs:
                            self.assertTrue(dlg.winfo_exists())
                finally:
                    for dlg in dialogs:
                        try:
                            if dlg.winfo_exists():
                                dlg.destroy()
                        except Exception:
                            pass
                    self._destroy_app(app)

    def test_update_dialog_sidebar_highlight_and_skip_version(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            with self._run_with_isolated_env(tmp, {"game_dir": str(mc_root)}):
                app = LauncherApp()
                try:
                    app.withdraw()
                    app.update()

                    release = ReleaseInfo(
                        tag_name="v9.9.9",
                        version="9.9.9",
                        name="Minecraft Launcher v9.9.9",
                        html_url="https://github.com/canmengG/cmmcluncher/releases/tag/v9.9.9",
                        published_at="2026-12-01T10:00:00Z",
                        body="Release notes sample",
                    )
                    result = UpdateCheckResult(
                        current_version="0.11.0",
                        latest=release,
                        has_update=True,
                    )
                    app._event_update_checked(result, manual=False)
                    self.assertIn("9.9.9", app.update_button.cget("text"))

                    dlg = UpdateDialog(app, result=result)
                    app._update_dialog = dlg
                    app.update()
                    self.assertTrue(dlg.winfo_exists())
                    self.assertIn("9.9.9", dlg.status_var.get())

                    app.set_appearance_mode("light", save=False)
                    app.update()
                    self.assertTrue(dlg.winfo_exists())

                    dlg._skip_version()
                    app.update()
                    self.assertNotIn("9.9.9", app.update_button.cget("text"))
                    self.assertIn("已跳过", dlg.status_var.get())

                    dlg._on_close()
                    app.update()
                    self.assertIsNone(app._update_dialog)
                finally:
                    self._destroy_app(app)

    def test_settings_page_persistence_memory_sync_and_dependency_flows(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            with (
                self._run_with_isolated_env(tmp, {"game_dir": str(mc_root)}),
                mock.patch(
                    "mc_launcher.ui.window.detect_system_memory",
                    return_value=SystemMemoryInfo(total_mb=16384, available_mb=12288),
                ),
            ):
                app = LauncherApp()
                try:
                    app.withdraw()
                    app.update()

                    # 1. Launch page simplification & 1-line summary + Java alert quick actions
                    self.assertFalse(hasattr(app, "java_entry"))
                    self.assertFalse(hasattr(app, "memory_spin"))
                    self.assertFalse(hasattr(app, "isolation_check"))
                    self.assertFalse(hasattr(app, "memory_hint_var"))
                    self.assertTrue(app.isolation_var.get())
                    self.assertTrue(app.auto_java_var.get())
                    self.assertTrue(app.memory_optimize_on_launch_var.get())

                    # Switching to a vanilla version without isolated data MUST keep isolation ON
                    summary = list_versions(ensure_game_root(mc_root))[0]
                    app.root_info = ensure_game_root(mc_root)
                    app.versions = [summary]
                    app.version_var.set(summary.label)
                    app.required_java_major = 17
                    rt17 = JavaRuntime(path=Path(r"C:\Java17\bin\java.exe"), version="17.0.10", major=17)
                    rt21 = JavaRuntime(path=Path(r"C:\Java21\bin\java.exe"), version="21.0.3", major=21)
                    app.java_runtimes = [rt21, rt17]
                    app._java_runtime = rt17
                    app.java_var.set(str(rt17.path))
                    with mock.patch.object(app, "_select_java_for_current_version"):
                        app._on_version_change()
                    app._update_java_hint()
                    app.update()
                    self.assertTrue(app.isolation_var.get())
                    self.assertIn("Java 17", app.launch_env_summary_var.get())
                    self.assertIn("自动内存", app.launch_env_summary_var.get())
                    self.assertIn("G1GC（默认）", app.launch_env_summary_var.get())
                    self.assertIn("版本隔离", app.launch_env_summary_var.get())
                    self.assertFalse(bool(app.launch_page.java_alert_actions.winfo_manager()))

                    # Missing or too-low Java reveals quick jump to Settings + Get Java
                    app.java_var.set("")
                    app._java_runtime = None
                    app._update_java_hint()
                    app.update()
                    self.assertIn("缺少 Java 17", app.launch_env_summary_var.get())
                    self.assertTrue(bool(app.launch_page.java_alert_actions.winfo_manager()))
                    app.launch_page.goto_settings_button.invoke()
                    app.update()
                    self.assertEqual(app._current_page, "settings")

                    # 2. Settings page controls: 5 GC presets, auto_java, memory opt, isolation persistence
                    self.assertIn("16.0 GB", app.settings_page.mem_summary_var.get())
                    self.assertEqual(len(app.settings_page.preset_combo.cget("values")), 5)
                    self.assertEqual(str(app.settings_page.java_combo.cget("state")), "disabled")
                    self.assertEqual(str(app.settings_page.browse_java_button.cget("state")), "disabled")
                    self.assertEqual(str(app.settings_page.java_manager_button.cget("state")), "normal")

                    # Disable auto_java and pick Java 21 from detected dropdown
                    app.auto_java_var.set(False)
                    app.settings_page._on_auto_java_toggle()
                    app.update()
                    self.assertEqual(str(app.settings_page.java_combo.cget("state")), "readonly")
                    self.assertEqual(str(app.settings_page.browse_java_button.cget("state")), "normal")
                    choice_21 = app._format_java_choice(rt21)
                    app.settings_page._on_java_choice_selected(choice_21)
                    self.assertEqual(app.java_var.get(), str(rt21.path))

                    # Manual memory optimization result updates summary banner
                    opt_res = MemoryOptimizationResult(
                        before=SystemMemoryInfo(total_mb=16384, available_mb=5120),
                        after=SystemMemoryInfo(total_mb=16384, available_mb=10240),
                        trimmed_processes=12,
                        skipped_processes=30,
                        supported=True,
                    )
                    app._event_memory_optimized(opt_res)
                    app.update()
                    self.assertIn("释放约 5.0 GB", app.settings_page.mem_opt_hint_var.get())
                    self.assertIn("10.0 GB", app.settings_page.mem_summary_var.get())

                    app.launch_preset_label_var.set("G1GC Aikar（大堆整合包）")
                    app.settings_page._on_preset_selected("G1GC Aikar（大堆整合包）")
                    app.auto_memory_var.set(False)
                    app.settings_page._on_auto_memory_toggle()
                    app.memory_optimize_on_launch_var.set(False)
                    app.isolation_var.set(False)
                    app._on_isolation_toggle()
                    app.settings_page._on_apply_recommended()
                    app.dep_required_label_var.set("自动下载")
                    app.dep_optional_label_var.set("安装时勾选")
                    app.auto_select_best_version_var.set(False)
                    app.dep_max_depth_var.set("4")
                    app.threads_var.set("12")
                    app._on_settings_changed()
                    app.update()

                    saved = json.loads(app._config_file().read_text(encoding="utf-8"))
                    self.assertEqual(saved["launch_preset"], "g1gc_aikar")
                    self.assertFalse(saved["auto_memory"])
                    self.assertFalse(saved["memory_optimize_on_launch"])
                    self.assertFalse(saved["auto_java"])
                    self.assertTrue(saved["java_manual"])
                    self.assertFalse(saved["isolated"])
                    self.assertIn("游戏根目录", app.launch_env_summary_var.get())
                    self.assertEqual(saved["dep_required_mode"], "auto")
                    self.assertEqual(saved["dep_optional_mode"], "ask")
                    self.assertFalse(saved["auto_select_best_version"])
                    self.assertEqual(saved["dep_max_depth"], 4)
                    self.assertEqual(saved["threads"], 12)
                    self.assertEqual(app._threads_value(), 12)

                    # 2. DependencyInstallDialog open, switch dependency version, confirm & close
                    root_proj = ContentProject(
                        id="sodium",
                        slug="sodium",
                        title="Sodium",
                        description="",
                        author="jellysquid3",
                        project_type="mod",
                        categories=(),
                        downloads=100,
                        follows=10,
                        date_modified=None,
                        source="modrinth",
                    )
                    dep_proj = ContentProject(
                        id="fabric-api",
                        slug="fabric-api",
                        title="Fabric API",
                        description="",
                        author="modmuss50",
                        project_type="mod",
                        categories=(),
                        downloads=200,
                        follows=20,
                        date_modified=None,
                        source="modrinth",
                    )
                    root_ver = ContentVersion(
                        id="v-sod",
                        project_id="sodium",
                        version_number="0.5.8",
                        name="0.5.8",
                        game_versions=("1.20.1",),
                        loaders=("fabric",),
                        version_type="release",
                        date_published=None,
                        downloads=100,
                        files=(
                            ContentFile(
                                filename="sodium-0.5.8.jar",
                                url="https://cdn.modrinth.com/data/sodium/sodium-0.5.8.jar",
                                size=512,
                                sha1="a" * 40,
                                primary=True,
                            ),
                        ),
                        dependencies=(
                            ContentDependency(project_id="fabric-api", dependency_type="required"),
                        ),
                    )
                    dep_v1 = ContentVersion(
                        id="v-fapi-1",
                        project_id="fabric-api",
                        version_number="0.92.0",
                        name="0.92.0",
                        game_versions=("1.20.1",),
                        loaders=("fabric",),
                        version_type="release",
                        date_published=None,
                        downloads=200,
                        files=(
                            ContentFile(
                                filename="fabric-api-0.92.0.jar",
                                url="https://cdn.modrinth.com/data/fapi/fabric-api-0.92.0.jar",
                                size=1024,
                                sha1="b" * 40,
                                primary=True,
                            ),
                        ),
                    )
                    dep_v2 = ContentVersion(
                        id="v-fapi-2",
                        project_id="fabric-api",
                        version_number="0.91.0",
                        name="0.91.0",
                        game_versions=("1.20.1",),
                        loaders=("fabric",),
                        version_type="release",
                        date_published=None,
                        downloads=150,
                        files=(
                            ContentFile(
                                filename="fabric-api-0.91.0.jar",
                                url="https://cdn.modrinth.com/data/fapi/fabric-api-0.91.0.jar",
                                size=1000,
                                sha1="c" * 40,
                                primary=True,
                            ),
                        ),
                    )
                    root_plan = build_content_plan(
                        root_proj, root_ver, root_ver.primary_file, mc_root, "mod"
                    )
                    dep_plan = build_content_plan(
                        dep_proj, dep_v1, dep_v1.primary_file, mc_root, "mod"
                    )
                    res = DependencyResolutionResult(
                        root_project=root_proj,
                        root_version=root_ver,
                        root_plan=root_plan,
                        dependencies=[
                            ResolvedDependency(
                                project_id="fabric-api",
                                dependency_type="required",
                                depth=1,
                                parent_project_id="sodium",
                                project=dep_proj,
                                selected_version=dep_v1,
                                available_versions=(dep_v1, dep_v2),
                                plan=dep_plan,
                                selected=True,
                            )
                        ],
                    )
                    picked: list = []
                    dlg = DependencyInstallDialog(
                        app,
                        result=res,
                        game_dir=mc_root,
                        content_type="mod",
                        target_dir=mc_root / "mods",
                        world_dir=None,
                        on_confirm=lambda plans: picked.extend(plans),
                    )
                    app.update()
                    self.assertTrue(dlg.winfo_exists())
                    self.assertIn("1 个前置", dlg.summary_var.get())
                    # Switch dependency version to 0.91.0
                    dlg._rows[0].ver_var.set(dlg._rows[0].labels[1])
                    dlg._on_dep_version_change(dlg._rows[0])
                    self.assertEqual(dlg._rows[0].current_plan.version.id, "v-fapi-2")
                    dlg._confirm()
                    app.update()
                    self.assertEqual(len(picked), 2)
                    self.assertEqual(picked[1].version.id, "v-fapi-2")

                    # 3. Auto mode no-popup batch enqueue smoke
                    app.auto_select_best_version_var.set(True)
                    app.dep_optional_label_var.set("不下载")
                    enqueued_titles: list[str] = []
                    with mock.patch.object(
                        app,
                        "enqueue_content_install",
                        side_effect=lambda plan, **kw: enqueued_titles.append(plan.project.title),
                    ):
                        app.content_page._handle_dependency_result(
                            res,
                            game_dir=mc_root,
                            content_type="mod",
                            target_dir=mc_root / "mods",
                            world_dir=None,
                            force_dialog=False,
                        )
                    self.assertEqual(enqueued_titles, ["Sodium", "Fabric API"])
                    self.assertIn("Sodium + 1 个前置", app.content_page.status_var.get())
                finally:
                    self._destroy_app(app)

    def test_prelaunch_memory_optimization_recomputes_auto_memory(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            mc_root = self._create_temp_minecraft(tmp)
            fake_java = tmp / "java.exe"
            fake_java.write_bytes(b"MZ")
            rt17 = JavaRuntime(path=fake_java, version="17.0.10", major=17)
            captured_opts: list = []

            class _DummyProc:
                stdout = []

                def wait(self) -> int:
                    return 0

                def poll(self):
                    return 0

            opt_result = MemoryOptimizationResult(
                before=SystemMemoryInfo(total_mb=16384, available_mb=4096),
                after=SystemMemoryInfo(total_mb=16384, available_mb=8192),
                trimmed_processes=10,
                skipped_processes=20,
                supported=True,
            )

            def _fake_build_plan(root, summary, opts):
                captured_opts.append(opts)
                return LaunchPlan(
                    command=[str(fake_java)],
                    cwd=mc_root,
                    version_id=summary.version_id,
                    game_dir=mc_root,
                    assets_dir=mc_root / "assets",
                    natives_dir=tmp / "natives",
                    java_path=fake_java,
                )

            with (
                self._run_with_isolated_env(tmp, {"game_dir": str(mc_root)}),
                mock.patch(
                    "mc_launcher.ui.window.detect_system_memory",
                    return_value=SystemMemoryInfo(total_mb=16384, available_mb=4096),
                ),
                mock.patch(
                    "mc_launcher.ui.controllers.launch_mixin.probe_java",
                    return_value=rt17,
                ),
                mock.patch(
                    "mc_launcher.ui.controllers.launch_mixin.optimize_system_memory",
                    return_value=opt_result,
                ) as opt_mock,
                mock.patch(
                    "mc_launcher.ui.controllers.launch_mixin.build_launch_plan",
                    side_effect=_fake_build_plan,
                ),
                mock.patch(
                    "mc_launcher.ui.controllers.launch_mixin.start_game",
                    return_value=_DummyProc(),
                ),
            ):
                app = LauncherApp()
                try:
                    app.withdraw()
                    summary = list_versions(ensure_game_root(mc_root))[0]
                    app.root_info = ensure_game_root(mc_root)
                    app.game_dir_var.set(str(mc_root))
                    app.versions = [summary]
                    app.selected_version = summary
                    app._current_version_loader = "Fabric"
                    app.required_java_major = 17
                    app._java_runtime = rt17
                    app.java_var.set(str(fake_java))
                    app.auto_memory_var.set(True)
                    app.memory_optimize_on_launch_var.set(True)
                    app.update()

                    app._launch()
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        app.update()
                        if captured_opts and not app._busy:
                            break
                        time.sleep(0.02)

                    self.assertEqual(opt_mock.call_count, 1)
                    self.assertEqual(len(captured_opts), 1)
                    # Before opt: 4096 free -> 2048 MB; after opt: 8192 free -> 6144 MB
                    self.assertEqual(captured_opts[0].memory_mb, 6144)
                    self.assertTrue(
                        any("释放约 4.0 GB" in line for line in app._launcher_log_lines)
                    )
                finally:
                    self._destroy_app(app)


if __name__ == "__main__":
    unittest.main()
