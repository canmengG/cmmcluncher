"""Game directory, Java selection, launch, and crash-diagnostics mixin."""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ...core.auth import validate_username
from ...core.cf_key import resolve_curseforge_api_key
from ...core.diagnostics import (
    CrashReport,
    diagnose_crash,
    export_diagnostic_bundle,
)
from ...core.errors import LauncherError
from ...core.java import discover_java, pick_java, probe_java, required_java_major
from ...core.launch import build_launch_plan, cleanup_plan, start_game, stop_game
from ...core.memory import (
    is_modded_loader,
    optimize_system_memory,
    recommend_memory_mb,
)
from ...core.models import (
    GameRoot,
    JavaRuntime,
    LaunchPlan,
    VersionSummary,
)
from ...core.msauth import (
    HttpAuthTransport,
    ensure_account_fresh,
)
from ...core.net import (
    human_size,
)
from ...core.paths import (
    normalize_game_root,
    version_game_dir,
)
from ...core.profiles import (
    LAUNCH_PRESETS,
    VersionProfile,
    load_version_profile,
    resolve_profile_launch_options,
)
from ...core.version import list_versions, load_merged_version
from ...core.version_admin import version_details
from ..dialogs import (
    CrashDiagnosticsDialog,
    JavaRuntimeDialog,
)
from ..theme import (
    ACCENT,
    BG,
    BORDER,
    INPUT,
    MUTED,
    RADIUS_CONTROL,
    RED,
    TEXT,
    YELLOW,
    apply_window_icon,
    center_toplevel,
    make_button,
    make_label,
    resource_path,
)


class LaunchControllerMixin:
    """Version loading, Java discovery, game launch, stop, and crash tools."""

    # ------------------------------------------------------------------
    # Configuration / directory loading
    # ------------------------------------------------------------------

    def _initial_load(self) -> None:
        if self.root_info is not None:
            return
        configured = str(self._config.get("game_dir", "")).strip()
        candidate = Path(configured) if configured else None
        if candidate is None or not candidate.exists():
            default = Path(os.environ.get("APPDATA", "")) / ".minecraft"
            if default.is_dir():
                candidate = default
        if candidate is not None and candidate.exists():
            self.game_dir_var.set(str(candidate))
            self._load_game_dir(candidate)
        else:
            self._set_status("等待选择游戏目录")
            self._append_log("启动器已就绪。", "success")
            self._append_log(
                "请选择包含 versions、libraries、assets 的游戏目录；"
                "支持版本隔离目录。",
                "muted",
            )
            if self._preferred_version:
                self._preferred_version = None

    def _browse_game_dir(self) -> None:
        initial = self.game_dir_var.get().strip()
        if not initial:
            initial = str(Path.home())
        selected = filedialog.askdirectory(
            title="选择 Minecraft 游戏目录",
            initialdir=initial,
            mustexist=True,
        )
        if selected:
            self.game_dir_var.set(selected)
            self._load_game_dir(selected)

    def _load_game_dir(self, path_text: str | Path) -> None:
        if self._busy or self.process is not None:
            return
        path_text = str(path_text).strip().strip('"')
        if not path_text:
            return
        try:
            root = normalize_game_root(path_text)
        except LauncherError as exc:
            self._set_status("游戏目录无效", RED)
            self._append_log(str(exc), "error")
            messagebox.showerror("游戏目录无效", str(exc), parent=self)
            return

        self.root_info = root
        self.game_dir_var.set(str(root.root))
        if self.selected_version is not None and not self._preferred_version:
            self._preferred_version = self.selected_version.version_id
        self.versions = []
        self.selected_version = None
        self.version_combo.configure(values=[""])
        self.version_var.set("")
        self._load_generation += 1
        generation = self._load_generation
        self._java_generation += 1
        self._set_busy(True, "正在扫描版本…")
        self._append_log(f"游戏目录：{root.root}", "info")
        if not root.assets_dir.is_dir():
            self._append_log("警告：未找到 assets 文件夹，启动时可能缺少资源。", "warning")

        def worker() -> None:
            try:
                versions = list_versions(root)
                self._post("versions_loaded", generation, root, versions)
                runtimes = discover_java(root.root)
                self._post("java_loaded", generation, root, runtimes)
            except Exception as exc:  # noqa: BLE001
                self._post("load_error", generation, str(exc))

        threading.Thread(target=worker, daemon=True, name="version-scan").start()

    def _refresh_versions(self) -> None:
        if self.root_info is not None:
            self._load_game_dir(str(self.root_info.root))
        else:
            self._load_game_dir(self.game_dir_var.get())

    def _event_load_error(self, generation: int, message: str) -> None:
        if generation != self._load_generation or self._closing:
            return
        self._set_busy(False, "加载失败")
        self._append_log(message, "error")
        messagebox.showerror("加载游戏目录失败", message, parent=self)

    def _event_versions_loaded(
        self, generation: int, root: GameRoot, versions: list[VersionSummary]
    ) -> None:
        if generation != self._load_generation or self._closing:
            return
        self.versions = versions
        labels = [version.label for version in versions]
        self.version_combo.configure(values=labels or [""])
        if not versions:
            self._set_busy(False, "未找到版本")
            self._append_log("versions 文件夹中没有可用版本。", "error")
            messagebox.showerror(
                "未找到版本",
                "没有扫描到可启动的版本。\n"
                "请确认 versions/<版本>/<版本>.json 和客户端 jar 存在。",
                parent=self,
            )
            return

        chosen: VersionSummary | None = None
        if self._preferred_version:
            chosen = next(
                (
                    item
                    for item in versions
                    if item.version_id == self._preferred_version
                    or item.folder_name == self._preferred_version
                ),
                None,
            )
            self._preferred_version = None
        if chosen is None:
            chosen = next(
                (
                    item
                    for item in versions
                    if item.version_type == "release" and item.jar_path is not None
                ),
                None,
            )
        if chosen is None:
            chosen = next(
                (item for item in versions if item.version_type == "release"),
                versions[0],
            )
        self.version_var.set(chosen.label)
        self.selected_version = chosen
        self._on_version_change()
        self._set_busy(False, "就绪")
        self._append_log(f"发现 {len(versions)} 个版本。", "success")
        self._append_log(f"已选择：{chosen.version_id}", "info")

    def _event_java_loaded(
        self, generation: int, root: GameRoot, runtimes: list[JavaRuntime]
    ) -> None:
        if generation != self._load_generation or self._closing:
            return
        self.java_runtimes = runtimes
        self._sync_java_choices()
        if not runtimes:
            self._append_log(
                "未检测到 Java。可在「设置 → 启动设置」点击“获取 Java…”下载或手动指定 java.exe。",
                "warning",
            )
            self.java_hint_var.set(
                "未检测到 Java；点击“获取 Java…”下载、查看官方下载网址或手动指定"
            )
            if hasattr(self, "settings_page"):
                self.settings_page.set_java_hint_color(YELLOW)
            self.update_launch_env_summary()
            return
        self._append_log(
            "检测到 Java：" + "，".join(f"Java {item.major}" for item in runtimes),
            "muted",
        )
        if not self._java_manual:
            self._select_java_for_current_version()
        else:
            self._update_java_hint()

    # ------------------------------------------------------------------
    # Version / Java selection
    # ------------------------------------------------------------------

    def _on_version_change(self, _value=None) -> None:
        if not self.versions:
            return
        label = self.version_var.get()
        summary = next((item for item in self.versions if item.label == label), None)
        if summary is None:
            return
        self.selected_version = summary
        profile, profile_warning = load_version_profile(summary)
        self._version_profile = profile
        if profile_warning:
            self._append_log(profile_warning, "warning")
        self._refresh_profile_badge()

        size_text = "未知"
        loader = "原版"
        isolated_text = "否"
        modified_text = "未知"
        if self.root_info is not None:
            try:
                details = version_details(self.root_info, summary)
                size_text = human_size(details.size_bytes)
                loader = details.loader
                isolated_text = details.isolation_text
                modified_text = details.modified_text
            except Exception:  # noqa: BLE001
                pass
        jar_state = "" if summary.jar_path else "  ·  客户端 jar 继承自父版本"
        self.version_hint_var.set(
            f"ID：{summary.version_id}  ·  类型：{summary.version_type or '未知'}  ·  "
            f"加载器：{loader}  ·  占用：{size_text}  ·  修改：{modified_text}  ·  "
            f"隔离：{isolated_text}{jar_state}"
        )
        self.version_hint_label.configure(text_color=MUTED)
        self._current_version_loader = loader
        self._update_actual_game_dir()
        self.sync_memory_ui()
        self._select_java_for_current_version()
        if self._java_manual:
            self._update_java_hint()

    def _on_isolation_toggle(self) -> None:
        self._update_actual_game_dir()
        self.update_launch_env_summary()
        self._save_config()

    def _update_actual_game_dir(self) -> None:
        if self.root_info is None or self.selected_version is None:
            self.game_dir_hint_var.set("实际游戏目录：—")
            return
        if self.isolation_var.get():
            game_dir = version_game_dir(self.selected_version)
            suffix = "（版本隔离）"
        else:
            game_dir = self.root_info.root
            suffix = "（游戏根目录）"
        self.game_dir_hint_var.set(f"实际游戏目录：{game_dir}  {suffix}")

    def _select_java_for_current_version(self) -> None:
        if self.root_info is None or self.selected_version is None:
            return
        self._java_generation += 1
        generation = self._java_generation
        root = self.root_info
        summary = self.selected_version
        runtimes = list(self.java_runtimes)

        def worker() -> None:
            try:
                loaded = load_merged_version(root, summary)
                required = required_java_major(loaded.data)
                chosen = pick_java(runtimes, required, root.root)
                self._post("java_selected", generation, summary.folder, required, chosen)
            except Exception:
                self._post("java_selected", generation, summary.folder, None, None)

        threading.Thread(target=worker, daemon=True, name="java-select").start()

    def _event_java_selected(
        self,
        generation: int,
        version_folder: Path,
        required: int | None,
        runtime: JavaRuntime | None,
    ) -> None:
        if generation != self._java_generation or self._closing:
            return
        if self.selected_version is None or self.selected_version.folder != version_folder:
            return
        self.required_java_major = required
        if runtime is not None and not self._java_manual:
            self._java_runtime = runtime
            self.java_var.set(str(runtime.path))
        self._update_java_hint()

        mismatched = required is not None and (
            runtime is None or runtime.major < required
        )
        if mismatched:
            key = (
                str(version_folder),
                required,
                runtime.major if runtime is not None else None,
            )
            if key != self._java_warning_key:
                self._java_warning_key = key
                detail = (
                    "未检测到可用 Java"
                    if runtime is None
                    else f"当前 Java {runtime.major} 低于要求的 Java {required}"
                )
                self._append_log(
                    f"此版本需要 Java {required}，{detail}。点击“获取 Java…”可下载"
                    "匹配运行时、选择安装位置、查看手动下载网址，或手动指定 java.exe。",
                    "warning",
                )
        else:
            self._java_warning_key = None

    def _format_java_choice(self, runtime: JavaRuntime) -> str:
        return f"Java {runtime.major} · {runtime.path}"

    def _sync_java_choices(self) -> None:
        if not hasattr(self, "settings_page"):
            return
        mapping: dict[str, Path] = {}
        labels: list[str] = []
        current_text = self.java_var.get().strip()
        selected_label = ""

        for rt in self.java_runtimes:
            label = self._format_java_choice(rt)
            if label in mapping:
                continue
            mapping[label] = rt.path
            labels.append(label)
            if current_text and str(rt.path) == current_text:
                selected_label = label

        if current_text and not selected_label:
            if (
                self._java_runtime is not None
                and str(self._java_runtime.path) == current_text
            ):
                custom_label = self._format_java_choice(self._java_runtime)
            else:
                custom_label = f"自定义 · {current_text}"
            mapping[custom_label] = Path(current_text)
            labels.insert(0, custom_label)
            selected_label = custom_label

        self._java_choice_map = mapping
        self.settings_page.set_java_choices(labels, selected_label)

    def _java_summary_status(self) -> tuple[str, str]:
        """Return ``(short_label, level)`` where level is ``ok``/``warn``/``error``."""
        path_text = self.java_var.get().strip()
        if self._version_profile.enabled and self._version_profile.java_path:
            path_text = self._version_profile.java_path.strip()

        if not path_text:
            if self.selected_version is None and self.root_info is None:
                return "Java 待检测", "ok"
            if self.required_java_major is not None:
                return f"缺少 Java {self.required_java_major}", "error"
            return "未检测到 Java", "error"

        runtime = self._java_runtime
        if runtime is None or str(runtime.path) != path_text:
            runtime = probe_java(path_text)
            if runtime is not None:
                self._java_runtime = runtime

        if runtime is None:
            return "Java 不可用", "error"

        if self.required_java_major is not None:
            if runtime.major < self.required_java_major:
                return (
                    f"Java {runtime.major}（需 Java {self.required_java_major}）",
                    "error",
                )
            if runtime.major > self.required_java_major:
                return (
                    f"Java {runtime.major}（建议 Java {self.required_java_major}）",
                    "warn",
                )
        return f"Java {runtime.major}", "ok"

    def _update_java_hint(self) -> None:
        path_text = self.java_var.get().strip()
        if self._version_profile.enabled and self._version_profile.java_path:
            path_text = self._version_profile.java_path.strip()
        color: str | tuple[str, str] = MUTED
        if not path_text:
            if self.required_java_major is not None:
                self.java_hint_var.set(
                    f"未选择 Java；此版本需要 Java {self.required_java_major}。"
                    "点击“获取 Java…”下载或查看手动下载网址"
                )
            else:
                self.java_hint_var.set(
                    "未选择 Java，请重新检测、手动浏览，或点击“获取 Java…”"
                )
            color = YELLOW
        else:
            runtime = self._java_runtime
            if runtime is None or str(runtime.path) != path_text:
                runtime = probe_java(path_text)
                if runtime is not None:
                    self._java_runtime = runtime

            if runtime is None:
                self.java_hint_var.set(
                    "无法运行该 Java，请检查路径；也可点击“获取 Java…”重新选择"
                )
                color = RED
            elif self.required_java_major is None:
                self.java_hint_var.set(
                    f"Java {runtime.version} · 未检测到版本要求（{runtime.path}）"
                )
                color = MUTED
            elif runtime.major == self.required_java_major:
                self.java_hint_var.set(
                    f"Java {runtime.version} · 与版本要求（Java {self.required_java_major}）匹配"
                )
                color = ACCENT
            elif runtime.major < self.required_java_major:
                self.java_hint_var.set(
                    f"Java {runtime.major} 过低，此版本建议 Java {self.required_java_major}；"
                    "点击“获取 Java…”下载匹配运行时或查看手动下载网址"
                )
                color = RED
            else:
                self.java_hint_var.set(
                    f"Java {runtime.major} 高于建议的 Java {self.required_java_major}，"
                    "可能仍可运行；也可点击“获取 Java…”安装匹配版本"
                )
                color = YELLOW

        if hasattr(self, "settings_page"):
            self.settings_page.set_java_hint_color(color)
        self._sync_java_choices()
        self.update_launch_env_summary()

    def _on_auto_java_toggle(self) -> None:
        if bool(self.auto_java_var.get()):
            self._java_runtime = None
            if self.root_info is not None and self.selected_version is not None:
                self._select_java_for_current_version()
            else:
                self._update_java_hint()
            self._append_log("已开启自动选择 Java，将按版本要求自动匹配。", "muted")
        else:
            if not self.java_var.get().strip() and self.java_runtimes:
                first = self.java_runtimes[0]
                self.java_var.set(str(first.path))
                self._java_runtime = first
            self._update_java_hint()
        self._save_config()

    def _on_java_choice_selected(self, label: str) -> None:
        path = self._java_choice_map.get(label)
        if path is None:
            return
        path_text = str(path)
        self.java_var.set(path_text)
        matched = next(
            (item for item in self.java_runtimes if str(item.path) == path_text),
            None,
        )
        self._java_runtime = matched
        self._update_java_hint()
        self._save_config()
        self._append_log(f"已手动选择 Java：{path_text}", "muted")

    def _redetect_java(self) -> None:
        root_path = self.root_info.root if self.root_info is not None else Path.cwd()
        self._append_log("正在重新检测本地 Java 运行时…", "muted")

        def worker() -> None:
            runtimes = discover_java(root_path)
            self._post("java_redetected", runtimes)

        threading.Thread(target=worker, daemon=True, name="java-redetect").start()

    def _event_java_redetected(self, runtimes: list[JavaRuntime]) -> None:
        if self._closing:
            return
        self.java_runtimes = runtimes
        self._sync_java_choices()
        if not runtimes:
            self._append_log("重新检测完成：未发现本地 Java。", "warning")
            self._update_java_hint()
            return
        self._append_log(
            "重新检测到 Java：" + "，".join(f"Java {item.major}" for item in runtimes),
            "success",
        )
        if not self._java_manual:
            self._select_java_for_current_version()
        else:
            self._update_java_hint()

    def _browse_java(self) -> None:
        selected = filedialog.askopenfilename(
            title="选择 java.exe",
            filetypes=[("Java executable", "java.exe"), ("All files", "*.*")],
        )
        if not selected:
            return
        self._java_manual = True
        self.java_var.set(selected)
        self._java_runtime = None
        self._update_java_hint()
        self._save_config()
        self._append_log(f"已选择 Java：{selected}", "muted")

        def worker() -> None:
            runtime = probe_java(selected)
            self._post("java_probed", selected, runtime)

        threading.Thread(target=worker, daemon=True, name="java-probe").start()

    def _event_java_probed(
        self, path_text: str, runtime: JavaRuntime | None
    ) -> None:
        if self._closing or self.java_var.get().strip() != path_text:
            return
        if runtime is None:
            self._java_runtime = None
            self._append_log("无法运行所选的 Java。", "error")
        else:
            self._java_runtime = runtime
            self._append_log(f"Java 可用：{runtime.version}", "success")
        self._update_java_hint()

    def _open_java_manager(self) -> None:
        if self._java_dialog is not None:
            try:
                if self._java_dialog.winfo_exists():
                    self._java_dialog.deiconify()
                    self._java_dialog.lift()
                    self._java_dialog.focus_force()
                    return
            except tk.TclError:
                pass
            self._java_dialog = None
        if self._busy or self.process is not None:
            messagebox.showinfo(
                "暂时无法打开",
                "游戏正在运行或启动器正在处理其他任务，请稍后再打开 Java 管理。",
                parent=self,
            )
            return
        self._java_dialog = JavaRuntimeDialog(self)

    def _event_java_dialog_event(self, kind: str, *payload) -> None:
        dialog = self._java_dialog
        if dialog is None or self._closing:
            return
        try:
            dialog.handle_event(kind, *payload)
        except tk.TclError:
            pass
        except Exception as exc:  # keep the main window alive
            self._append_log(f"Java 管理界面事件失败：{exc}", "error")

    def _remind_missing_java(self, reason: str) -> None:
        required = self.required_java_major
        need = (
            f"此版本建议 Java {required}" if required else "未检测到 Java 版本要求"
        )
        answer = messagebox.askyesnocancel(
            "缺少可用的 Java",
            f"{reason}\n\n{need}，当前无法直接启动。\n\n"
            "是：打开“Java 运行时管理”（可选择安装位置、确认后下载，"
            "或查看手动下载网址）\n"
            "否：手动选择已有的 java.exe\n"
            "取消：返回启动页",
            parent=self,
        )
        if answer is True:
            self._open_java_manager()
        elif answer is False:
            self._browse_java()

    # ------------------------------------------------------------------
    # Launch
    # ------------------------------------------------------------------

    def _launch(self) -> None:
        if self._busy or self.process is not None:
            return
        if self.root_info is None or self.selected_version is None:
            messagebox.showwarning(
                "还没有选择版本",
                "请先选择游戏目录，并等待版本扫描完成。",
                parent=self,
            )
            return

        try:
            entry_root = normalize_game_root(self.game_dir_var.get())
        except LauncherError as exc:
            messagebox.showerror("游戏目录无效", str(exc), parent=self)
            return
        if entry_root.root != self.root_info.root:
            self._load_game_dir(entry_root.root)
            messagebox.showinfo(
                "正在加载新目录",
                "检测到游戏目录已修改，正在重新扫描版本。\n"
                "扫描完成后请再次点击“启动游戏”。",
                parent=self,
            )
            return

        account = self._ms_account
        try:
            username = validate_username(
                account.name if account is not None else self.username_var.get()
            )
        except LauncherError as exc:
            messagebox.showerror("玩家名无效", str(exc), parent=self)
            return
        global_settings = self.global_launch_settings()
        try:
            global_settings = global_settings.validated()
        except LauncherError as exc:
            messagebox.showerror("全局启动设置无效", str(exc), parent=self)
            return

        if global_settings.auto_memory:
            try:
                default_memory = int(self.memory_var.get())
                if not 512 <= default_memory <= 65536:
                    default_memory = 2048
            except ValueError:
                default_memory = 2048
        else:
            try:
                default_memory = int(self.memory_var.get())
                if not 512 <= default_memory <= 65536:
                    raise ValueError
            except ValueError:
                messagebox.showerror(
                    "内存设置无效", "内存需为 512 到 65536 之间的整数 MB。", parent=self
                )
                return

        active_profile = (
            self._version_profile if self._version_profile.enabled else VersionProfile()
        )
        java_text = active_profile.java_path.strip() or self.java_var.get().strip()
        if not java_text:
            self._remind_missing_java("还没有选择 Java。")
            return
        java_path = Path(java_text)
        if not java_path.is_file():
            self._remind_missing_java(f"找不到 Java：\n{java_path}")
            return
        runtime = (
            self._java_runtime
            if self._java_runtime is not None
            and str(self._java_runtime.path) == java_text
            else probe_java(java_path)
        )
        if runtime is None:
            self._remind_missing_java(f"无法运行所选 Java：\n{java_path}")
            return
        if (
            self.required_java_major is not None
            and runtime.major < self.required_java_major
        ):
            answer = messagebox.askyesnocancel(
                "Java 版本过低",
                f"此版本建议 Java {self.required_java_major}，"
                f"当前选择的是 Java {runtime.major}，直接启动很可能失败。\n\n"
                "是：打开“Java 运行时管理”，下载或选择匹配的 Java\n"
                "否：仍然用当前 Java 尝试启动\n"
                "取消：返回启动页",
                parent=self,
            )
            if answer is None:
                return
            if answer is True:
                self._open_java_manager()
                return
            self._append_log(
                f"用户选择继续使用 Java {runtime.major}（建议 Java "
                f"{self.required_java_major}）。",
                "warning",
            )
        elif (
            self.required_java_major is not None
            and runtime.major > self.required_java_major
        ):
            self._append_log(
                f"提示：Java {runtime.major} 高于建议的 Java "
                f"{self.required_java_major}，若启动失败请改用匹配版本。",
                "warning",
            )

        self.refresh_system_memory(redetect=True)
        is_modded = is_modded_loader(self._current_version_loader)
        preset_warnings: list[str] = []
        try:
            options = resolve_profile_launch_options(
                username=username,
                default_java_path=Path(self.java_var.get().strip() or java_text),
                default_memory_mb=default_memory,
                isolated=bool(self.isolation_var.get()),
                profile=self._version_profile,
                global_settings=global_settings,
                java_major=runtime.major,
                system_memory=self._system_memory,
                is_modded=is_modded,
                warnings_out=preset_warnings,
                account=account,
            )
        except LauncherError as exc:
            messagebox.showerror("版本设置无效", str(exc), parent=self)
            return

        self._user_terminated = False
        self._launch_started_at = time.time()
        self._launch_game_lines.clear()
        self._last_crash_report = None
        self._apply_account_state()
        self._save_config()
        self._set_busy(True, "正在准备启动…")
        account_text = (
            f"微软账户：{username}" if account is not None else f"玩家：{username}"
        )
        preset_info = LAUNCH_PRESETS[global_settings.preset]
        has_profile_memory = (
            active_profile.enabled and active_profile.memory_mb is not None
        )
        mem_mode = (
            "单版本覆盖"
            if has_profile_memory
            else ("自动分配" if global_settings.auto_memory else "手动")
        )
        root = self.root_info
        summary = self.selected_version

        def worker() -> None:
            plan: LaunchPlan | None = None
            launch_options = options
            try:
                if global_settings.memory_optimize_on_launch:
                    self._post("log", "正在启动前整理系统空闲内存…", "muted")
                    opt_result = optimize_system_memory()
                    self._post("launch_memory_optimized", opt_result)
                    self._post(
                        "log",
                        opt_result.summary_text(),
                        "success" if opt_result.reclaimed_mb > 0 else "muted",
                    )
                    if global_settings.auto_memory and not has_profile_memory:
                        recomputed_mb = recommend_memory_mb(
                            opt_result.after,
                            is_modded=is_modded,
                            preset=global_settings.preset,
                        )
                        launch_options = replace(launch_options, memory_mb=recomputed_mb)

                self._post(
                    "log",
                    f"准备启动 {summary.version_id}"
                    f"（{account_text}，内存：{launch_options.memory_mb} MB/{mem_mode}，GC 预设：{preset_info.label}）",
                    "info",
                )
                for warn in preset_warnings:
                    self._post("log", warn, "warning")
                if active_profile.enabled:
                    self._post("log", active_profile.summary_text(), "muted")

                runtime_inner = probe_java(java_path)
                if runtime_inner is None:
                    raise LauncherError(f"无法运行 Java：{java_path}")
                self._post("java_runtime", runtime_inner)
                if (
                    self.required_java_major is not None
                    and runtime_inner.major != self.required_java_major
                ):
                    self._post(
                        "log",
                        f"警告：当前 Java {runtime_inner.major} 与建议的 Java "
                        f"{self.required_java_major} 不一致，若启动失败请更换 Java。",
                        "warning",
                    )
                if launch_options.account is not None:
                    self._post("log", "正在检查微软登录状态…", "muted")
                    fresh = ensure_account_fresh(
                        launch_options.account, HttpAuthTransport()
                    )
                    if fresh != launch_options.account:
                        launch_options = replace(launch_options, account=fresh)
                        self._post("ms_account_refreshed", fresh)
                if self._closing:
                    return
                plan = build_launch_plan(root, summary, launch_options)
                self._post("plan", plan)
                if self._closing:
                    cleanup_plan(plan)
                    return
                process = start_game(plan)
                self._post("started", plan, process)
                if process.stdout is not None:
                    for line in process.stdout:
                        self._post("game_log", line)
                code = process.wait()
                self._post("game_exit", code, plan)
            except Exception as exc:  # noqa: BLE001
                if plan is not None:
                    cleanup_plan(plan)
                self._post("launch_error", str(exc))
            finally:
                self._post("worker_done")

        threading.Thread(target=worker, daemon=True, name="launch-worker").start()

    def _event_log(self, message: str, level: str = "info") -> None:
        if self._closing:
            return
        tag = (
            level
            if level in ("info", "muted", "success", "warning", "error", "command", "game")
            else "info"
        )
        self._append_log(message, tag)

    def _event_java_runtime(self, runtime: JavaRuntime) -> None:
        self._java_runtime = runtime

    def _event_plan(self, plan: LaunchPlan) -> None:
        self._append_log(f"游戏目录：{plan.game_dir}", "muted")
        self._append_log(f"资源目录：{plan.assets_dir}", "muted")
        command_line = plan.command_line
        command_line = re.sub(
            r"(--accessToken(?:=|\s+))(\S+)", r"\1<redacted>", command_line
        )
        if len(command_line) > 5000:
            command_line = command_line[:5000] + " …"
        self._append_log("启动命令：" + command_line, "command")
        for warning in plan.warnings:
            self._append_log(warning, "warning")

    def _event_started(
        self, plan: LaunchPlan, process: subprocess.Popen[str]
    ) -> None:
        self.process = process
        self._active_plan = plan
        self._set_busy(True, "游戏运行中")
        self.launch_button.configure(text="游戏运行中", state="disabled")
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.configure(state="normal", text="结束游戏")
            self.stop_game_button.grid()
        self._append_log("游戏进程已启动。", "success")

    def _stop_game(self) -> None:
        proc = self.process
        if proc is None or proc.poll() is not None:
            return
        if not messagebox.askyesno(
            "结束游戏进程",
            "确定要强制结束当前正在运行的游戏进程吗？未保存的世界进度可能会丢失。",
            parent=self,
        ):
            return
        self._user_terminated = True
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.configure(state="disabled", text="正在结束…")
        self._set_status("正在结束游戏…", YELLOW)
        self._append_log("正在请求结束游戏进程…", "warning")

        def worker() -> None:
            clean = stop_game(proc, timeout=3.0)
            self._post(
                "log",
                "游戏进程已结束。" if clean else "游戏进程已强行终止。",
                "warning",
            )

        threading.Thread(target=worker, daemon=True, name="stop-game").start()

    def _current_username(self) -> str:
        if self._ms_account is not None and self._ms_account.name:
            return self._ms_account.name
        if hasattr(self, "username_var"):
            return self.username_var.get().strip()
        return ""

    def _current_secrets(self) -> list[str]:
        secrets: list[str] = []
        if self._ms_account is not None:
            for item in (
                self._ms_account.access_token,
                self._ms_account.refresh_token,
                self._ms_account.client_id,
                self._ms_account.xuid,
            ):
                if item:
                    secrets.append(item)
        for key in ("ms_client_id", "curseforge_api_key"):
            val = str(self._config.get(key, "") or "").strip()
            if val:
                secrets.append(val)
        builtin_cf_key = resolve_curseforge_api_key()
        if builtin_cf_key:
            secrets.append(builtin_cf_key)
        env_user = os.environ.get("USERNAME", "").strip()
        if env_user:
            secrets.append(env_user)
        return secrets

    def _resolve_current_game_dir(self) -> Path | None:
        if self.selected_version is not None and bool(self.isolation_var.get()):
            return version_game_dir(self.selected_version)
        if self.root_info is not None:
            return self.root_info.root
        raw = self.game_dir_var.get().strip() if hasattr(self, "game_dir_var") else ""
        if not raw:
            return None
        try:
            return normalize_game_root(raw).root
        except LauncherError:
            candidate = Path(raw).expanduser()
            return candidate if candidate.is_dir() else None

    def _export_crash_bundle(self, report: CrashReport, destination: Path) -> Path:
        profile_snapshot = (
            self._version_profile.to_dict()
            if hasattr(self, "_version_profile") and self._version_profile.enabled
            else None
        )
        return export_diagnostic_bundle(
            report,
            destination,
            launcher_log_lines=list(self._launcher_log_lines),
            config_snapshot=dict(self._config),
            profile_snapshot=profile_snapshot,
            extra_secrets=self._current_secrets(),
            username=self._current_username(),
        )

    def _open_crash_diagnostics(
        self, report: CrashReport | None = None
    ) -> CrashDiagnosticsDialog | None:
        if self._closing:
            return None
        target_report = report
        if target_report is None:
            current_dir = self._resolve_current_game_dir()
            current_ver = (
                self.selected_version.version_id if self.selected_version else ""
            )
            if (
                self._last_crash_report is not None
                and self._last_crash_report.game_dir == current_dir
                and self._last_crash_report.version_id == current_ver
            ):
                target_report = self._last_crash_report
            else:
                target_report = diagnose_crash(
                    game_dir=current_dir,
                    version_id=current_ver,
                    log_lines=list(self._launch_game_lines),
                    java_path=self.java_var.get().strip(),
                    required_java_major=self.required_java_major,
                    detected_java_major=(
                        self._java_runtime.major if self._java_runtime is not None else None
                    ),
                    extra_secrets=self._current_secrets(),
                    username=self._current_username(),
                )
        if self._crash_dialog is not None:
            try:
                if self._crash_dialog.winfo_exists():
                    self._crash_dialog._on_close()
            except tk.TclError:
                pass
            self._crash_dialog = None
        self._crash_dialog = CrashDiagnosticsDialog(self, target_report)
        return self._crash_dialog

    def _event_game_log(self, line: str) -> None:
        text = line.rstrip("\r\n")
        if not text:
            return
        self._launch_game_lines.append(text)
        tag = "warning" if re.search(r"\bWARN\b|警告", text) else "game"
        if re.search(r"\bERROR\b|Exception|错误", text):
            tag = "error"
        self._append_log(text, tag)

    def _event_game_exit(self, code: int, plan: LaunchPlan) -> None:
        cleanup_plan(plan)
        self.process = None
        self._active_plan = None
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.grid_remove()
        self._set_busy(False)
        if self._user_terminated:
            self._user_terminated = False
            self._set_status("已手动结束游戏", YELLOW)
            self._append_log(f"游戏进程已由用户结束（退出代码 {code}）。", "warning")
        elif code == 0:
            self._set_status("游戏已正常退出", ACCENT)
            self._append_log("游戏进程已退出（代码 0）。", "success")
        else:
            self._set_status(f"游戏异常退出（代码 {code}）", RED)
            self._append_log(f"游戏进程已退出，退出代码：{code}。", "error")
            detected_major = (
                self._java_runtime.major if self._java_runtime is not None else None
            )
            report = diagnose_crash(
                game_dir=plan.game_dir,
                exit_code=code,
                version_id=plan.version_id,
                log_lines=list(self._launch_game_lines),
                since_epoch=self._launch_started_at,
                java_path=plan.java_path,
                required_java_major=self.required_java_major,
                detected_java_major=detected_major,
                extra_secrets=self._current_secrets(),
                username=self._current_username(),
            )
            self._last_crash_report = report
            self._append_log(f"崩溃自动诊断：{report.summary}", "warning")
            if not self._closing:
                self._open_crash_diagnostics(report=report)

    def _event_launch_error(self, message: str) -> None:
        self.process = None
        self._active_plan = None
        if hasattr(self, "stop_game_button"):
            self.stop_game_button.grid_remove()
        self._user_terminated = False
        self._set_busy(False, "启动失败")
        self._append_log(message, "error")
        if not self._closing:
            self._show_error_dialog("启动失败", message)

    def _show_error_dialog(self, title: str, message: str) -> None:
        """Show a copyable, scrollable error modal."""
        dialog = ctk.CTkToplevel(self)
        dialog.title(title)
        dialog.configure(fg_color=BG)
        dialog.minsize(560, 280)
        dialog.transient(self)
        dialog.grab_set()
        apply_window_icon(dialog, resource_path)

        header = ctk.CTkFrame(dialog, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(16, 10))
        make_label(
            header,
            title,
            font_family=self._font_family,
            size=16,
            weight="bold",
            text_color=RED,
        ).pack(side="left")

        details = ctk.CTkTextbox(
            dialog,
            fg_color=INPUT,
            border_color=BORDER,
            border_width=1,
            text_color=TEXT,
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="char",
            corner_radius=RADIUS_CONTROL,
        )
        details.pack(fill="both", expand=True, padx=20)
        details.insert("1.0", message)
        details.configure(state="disabled")

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=20, pady=14)

        def copy_message() -> None:
            self.clipboard_clear()
            self.clipboard_append(message)

        def close_dialog() -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        make_button(
            buttons,
            "复制错误信息",
            copy_message,
            font_family=self._font_family,
        ).pack(side="left")
        make_button(
            buttons,
            "关闭",
            close_dialog,
            primary=True,
            font_family=self._font_family,
        ).pack(side="right")

        center_toplevel(dialog, self, 760, 430)
        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        dialog.wait_window()

    def _event_worker_done(self) -> None:
        if self._closing:
            return
        if self.process is None and not self._busy:
            self._set_busy(False)

