"""Command-line entry point and headless diagnostics for the launcher."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from . import APP_VERSION
from .core.diagnostics import (
    diagnose_crash,
    export_diagnostic_bundle,
    format_crash_report,
)
from .core.errors import LauncherError
from .core.install import (
    build_local_plan,
    format_verify_report,
    verify_plan,
)
from .core.java import discover_java, pick_java, probe_java, required_java_major
from .core.launch import build_launch_plan, cleanup_plan
from .core.manifest import KIND_LABELS, filter_versions, load_manifest
from .core.mirrors import SOURCES, get_source, loader_allowed_hosts
from .core.models import MicrosoftAccount, VersionSummary
from .core.msauth import (
    AuthError,
    HttpAuthTransport,
    clear_saved_account,
    load_saved_account,
    login_device_code,
    save_account,
    validate_client_id,
)
from .core.net import CancelledError, HttpClient, human_size
from .core.paths import (
    ensure_game_root,
    has_isolated_game_data,
    normalize_game_root,
    resolve_game_dir,
)
from .core.profiles import (
    load_version_profile,
    profile_path,
    resolve_profile_launch_options,
)
from .core.settings import (
    ignored_update_version,
    load_config,
    resolve_client_id,
    save_client_id,
)
from .core.updates import check_for_updates, format_update_result
from .core.version import list_versions, load_merged_version
from .core.version_admin import (
    format_version_table,
    list_version_details,
)


def _default_username() -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "", os.environ.get("USERNAME", ""))[:16]
    return name or "Steve"


def _choose_version(
    versions: list[VersionSummary], requested: str | None
) -> VersionSummary:
    if not versions:
        raise LauncherError("versions 文件夹中没有可用版本。")
    if requested:
        for version in versions:
            if requested in (version.version_id, version.folder_name):
                return version
        raise LauncherError(f"找不到版本：{requested}")
    return next(
        (version for version in versions if version.version_type == "release"),
        versions[0],
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="MinecraftLauncher",
        description=(
            "Minecraft launcher: local launch, version download, "
            "Fabric/Forge install and integrity repair."
        ),
    )
    parser.add_argument("--game-dir", help="Minecraft root containing versions/libraries/assets")
    parser.add_argument("--game-version", help="Version id or folder name")
    parser.add_argument("--username", default=_default_username(), help="Offline player name")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Ignore a saved Microsoft account and launch with the offline username",
    )
    parser.add_argument(
        "--ms-client-id",
        help="Azure Application (client) ID for --login-microsoft/--account-info",
    )
    parser.add_argument(
        "--login-microsoft",
        action="store_true",
        help="Sign in with a Microsoft account using the device-code flow",
    )
    parser.add_argument(
        "--logout-microsoft",
        action="store_true",
        help="Delete the saved Microsoft login token",
    )
    parser.add_argument(
        "--account-info",
        action="store_true",
        help="Show the saved Microsoft account (never prints tokens)",
    )
    parser.add_argument("--java", help="Path to java.exe")
    parser.add_argument(
        "--memory",
        type=int,
        default=None,
        help="Maximum heap in MB (default: enabled version profile or 2048)",
    )
    parser.add_argument(
        "--jvm-args",
        default=None,
        help="Extra JVM flags (overrides version profile custom_jvm_args)",
    )
    parser.add_argument("--width", type=int, default=None, help="Custom game window width")
    parser.add_argument("--height", type=int, default=None, help="Custom game window height")
    parser.add_argument(
        "--fullscreen",
        action="store_true",
        default=None,
        help="Start game in fullscreen (--fullscreen)",
    )
    parser.add_argument(
        "--quick-play-server",
        default=None,
        help="Connect directly to a server on launch (host or host:port)",
    )
    parser.add_argument(
        "--profile-show",
        action="store_true",
        help="Show per-version .mc-launcher-profile.json settings as JSON",
    )
    parser.add_argument(
        "--isolated",
        dest="isolated",
        action="store_true",
        help="Use versions/<version> as the game directory",
    )
    parser.add_argument(
        "--no-isolated",
        dest="isolated",
        action="store_false",
        help="Use the game root as the game directory",
    )
    parser.set_defaults(isolated=None)
    parser.add_argument("--natives-dir", help="Use this native directory instead of a temp one")
    parser.add_argument("--list-versions", action="store_true", help="List installed versions")
    parser.add_argument(
        "--details",
        action="store_true",
        help="With --list-versions: show type, loader, size, modified time and isolation",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve files and print the command without starting Java",
    )
    parser.add_argument("--version", action="version", version=APP_VERSION)

    # Downloader / installer
    parser.add_argument(
        "--source",
        choices=[item.id for item in SOURCES.values()],
        default="bmclapi",
        help="Download provider (default: bmclapi, official Mojang also available)",
    )
    parser.add_argument(
        "--list-remote",
        action="store_true",
        help="List versions available from the selected download source",
    )
    parser.add_argument(
        "--remote-type",
        choices=list(KIND_LABELS),
        default="release",
        help="Filter remote versions by type",
    )
    parser.add_argument(
        "--install",
        metavar="VERSION",
        help="Install or repair one game version, then optionally a loader",
    )
    parser.add_argument(
        "--loader",
        choices=["vanilla", "fabric", "forge", "neoforge", "quilt"],
        default="vanilla",
        help="Loader to install with --install",
    )
    parser.add_argument(
        "--loader-version",
        help="Exact Fabric/Forge/NeoForge/Quilt build; default uses --loader-channel",
    )
    parser.add_argument(
        "--loader-channel",
        choices=["stable", "latest", "all"],
        default="stable",
        help="Loader release channel",
    )
    parser.add_argument(
        "--verify",
        metavar="VERSION",
        help="Deep-verify an installed version and print a report",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Only check file existence/size (skip SHA-1) for --verify/--install",
    )
    parser.add_argument(
        "--workers",
        "--threads",
        dest="workers",
        type=int,
        default=6,
        help="Parallel file downloads (default: 6)",
    )
    parser.add_argument(
        "--segments",
        type=int,
        default=4,
        help="Connections per large file (>= 8 MB); 0 or 1 disables (default: 4)",
    )
    parser.add_argument(
        "--diagnose-crash",
        action="store_true",
        help="Analyze the latest crash report or logs and print a redacted diagnostic summary",
    )
    parser.add_argument(
        "--crash-log",
        metavar="PATH",
        help="Specific crash report or log file to diagnose with --diagnose-crash/--export-diagnostics",
    )
    parser.add_argument(
        "--export-diagnostics",
        metavar="ZIP_PATH",
        help="Export a redacted diagnostic .zip bundle",
    )
    parser.add_argument(
        "--check-update",
        action="store_true",
        help="Check GitHub Releases for a newer launcher version (read-only)",
    )
    return parser


def _redact_command(command: list[str]) -> list[str]:
    result: list[str] = []
    hide = False
    for part in command:
        if hide:
            result.append("<redacted>")
            hide = False
            continue
        if part == "--accessToken":
            result.append(part)
            hide = True
            continue
        if part.startswith("--accessToken="):
            result.append("--accessToken=<redacted>")
            continue
        result.append(part)
    return result


def _redact_command_line(text: str) -> str:
    return re.sub(r"(--accessToken(?:=|\s+))(\S+)", r"\1<redacted>", text)


def _cli_account(args: argparse.Namespace) -> MicrosoftAccount | None:
    if getattr(args, "offline", False):
        return None
    try:
        return load_saved_account()
    except LauncherError as exc:
        print(f"警告：{exc}；将使用离线账户。", file=sys.stderr)
        return None


def _doctor(args: argparse.Namespace) -> int:
    if not args.game_dir:
        print("ERROR: --game-dir is required with --list-versions or --dry-run", file=sys.stderr)
        return 2
    try:
        root = normalize_game_root(args.game_dir)
        versions = list_versions(root)
        if args.list_versions:
            if not versions:
                print("No installed versions found.")
                return 1
            if args.details:
                print(format_version_table(list_version_details(root)))
                return 0
            for version in versions:
                jar = "jar" if version.jar_path else "inherited"
                print(
                    f"{version.version_id}\t{version.version_type or '-'}\t"
                    f"{version.folder_name}\t{jar}"
                )
            return 0

        summary = _choose_version(versions, args.game_version)
        profile, profile_warning = load_version_profile(summary)
        if args.profile_show:
            sidecar = profile_path(summary)
            payload = {
                "version": summary.version_id,
                "folder": summary.folder_name,
                "profile_path": str(sidecar),
                "exists": sidecar.is_file(),
                "warning": profile_warning,
                "profile": profile.to_dict(),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        loaded = load_merged_version(root, summary)
        required = required_java_major(loaded.data)
        override_java = Path(args.java) if args.java else None
        runtime = pick_java(discover_java(root.root), required, root.root)
        default_java = runtime.path if runtime else Path("java")

        account = _cli_account(args)
        if account is not None and account.expires_at <= time.time():
            print(
                "警告：保存的微软登录已过期；图形界面启动时会尝试刷新，"
                "dry-run 仅使用当前令牌。",
                file=sys.stderr,
            )
        isolated = args.isolated
        if isolated is None:
            isolated = has_isolated_game_data(summary)
        uses_owned_natives = args.natives_dir is None
        natives_dir = Path(args.natives_dir) if args.natives_dir else Path.cwd() / "build" / "dry-run-natives"
        options = resolve_profile_launch_options(
            username=args.username,
            default_java_path=default_java,
            default_memory_mb=2048,
            isolated=isolated,
            profile=profile,
            account=account,
            natives_dir=natives_dir,
            check_writable=False,
            override_java_path=override_java,
            override_memory_mb=args.memory,
            override_jvm_args=args.jvm_args,
            override_width=args.width,
            override_height=args.height,
            override_fullscreen=args.fullscreen,
            override_server=args.quick_play_server,
        )
        plan = build_launch_plan(root, summary, options)
        warnings = list(plan.warnings)
        if profile_warning:
            warnings.append(profile_warning)
        payload = {
            "version": summary.version_id,
            "version_type": summary.version_type,
            "game_dir": str(plan.game_dir),
            "assets_dir": str(plan.assets_dir),
            "java": str(plan.java_path),
            "required_java": required,
            "isolated": isolated,
            "profile_enabled": profile.enabled,
            "memory_mb": options.memory_mb,
            "custom_jvm_args": list(options.custom_jvm_args),
            "resolution": (
                f"{options.window_width}x{options.window_height}"
                if options.custom_resolution
                else None
            ),
            "fullscreen": options.fullscreen,
            "quick_play_server": options.quick_play_server or None,
            "account": "microsoft" if account is not None else "offline",
            "warnings": warnings,
            "command": _redact_command(plan.command),
            "command_line": _redact_command_line(plan.command_line),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if uses_owned_natives:
            shutil.rmtree(plan.natives_dir, ignore_errors=True)
        else:
            cleanup_plan(plan)
        return 0
    except LauncherError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def _print_progress(progress) -> None:
    if progress.total_bytes:
        percent = min(100.0, progress.done_bytes * 100.0 / progress.total_bytes)
        prefix = f"\r{progress.phase:12s} {percent:5.1f}%"
    else:
        prefix = f"\r{progress.phase:12s}"
    text = (
        f"{prefix}  {human_size(progress.done_bytes)} / "
        f"{human_size(progress.total_bytes)}  "
        f"{progress.done_files}/{progress.total_files}  "
        f"{progress.label}  {progress.current[:50]}"
    )
    print(text[:160].ljust(150), end="", flush=True)


def _log(message: str, level: str = "info") -> None:
    if level == "muted":
        return
    print(f"[{level}] {message}", flush=True)


def _list_remote(args: argparse.Namespace) -> int:
    source = get_source(args.source)
    client = HttpClient(
        source.allowed_hosts,
        strict_redirects=source.strict_redirects,
        logger=lambda message: None,
    )
    try:
        manifest = load_manifest(source, client=client, force=True)
    except LauncherError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"下载源：{source.name}")
    print(
        f"最新正式版：{manifest.latest_release or '-'}    "
        f"最新快照：{manifest.latest_snapshot or '-'}    "
        f"共 {len(manifest.versions)} 个版本"
    )
    print(f"{'版本':<28} {'类型':<10} {'发布日期':<12}")
    for version in filter_versions(manifest.versions, args.remote_type):
        print(f"{version.id:<28} {version.type_label:<10} {version.date_text:<12}")
    return 0


def _verify_installed(args: argparse.Namespace) -> int:
    if not args.game_dir or not args.verify:
        print("ERROR: --game-dir and --verify are required", file=sys.stderr)
        return 2
    try:
        root = normalize_game_root(args.game_dir)
        source = get_source(args.source)
        plan = build_local_plan(root, args.verify, source, logger=_log)
        report = verify_plan(plan, deep=not args.fast)
        print(format_verify_report(report))
        if plan.warnings:
            print("提示：")
            for item in plan.warnings:
                print(f"  - {item}")
        return 0 if report.healthy else 1
    except LauncherError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def _install(args: argparse.Namespace) -> int:
    if not args.game_dir or not args.install:
        print("ERROR: --game-dir and --install are required", file=sys.stderr)
        return 2
    from .core.loaders import install_selected

    try:
        root = ensure_game_root(args.game_dir)
        source = get_source(args.source)
        client = HttpClient(
            loader_allowed_hosts(source),
            strict_redirects=False,
            logger=lambda message: None,
            segments=max(0, min(16, args.segments)),
        )
        java_path = Path(args.java) if args.java else None
        print(
            f"开始安装：Minecraft {args.install} / {args.loader} "
            f"/ 源 {source.name}（文件并发 {max(1, min(12, args.workers))}，"
            f"大文件分段 {max(0, min(16, args.segments))}）",
            flush=True,
        )
        outcome = install_selected(
            root,
            source,
            args.install,
            loader=args.loader,
            loader_version=args.loader_version,
            loader_channel=args.loader_channel,
            java_path=java_path,
            client=client,
            logger=_log,
            progress=_print_progress,
            deep=not args.fast,
            workers=max(1, min(12, args.workers)),
        )
        print()
        print(format_verify_report(outcome.verify))
        print(
            f"本次下载 {outcome.downloaded_files} 个文件 / "
            f"{human_size(outcome.downloaded_bytes)}，"
            f"跳过 {outcome.skipped_files} 个已完整文件。"
        )
        if outcome.warnings:
            print("提示：")
            for item in outcome.warnings:
                print(f"  - {item}")
        return 0 if outcome.healthy else 1
    except CancelledError:
        print("\n已取消。", file=sys.stderr)
        return 130
    except LauncherError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1


def _login_microsoft(args: argparse.Namespace) -> int:
    client_id = resolve_client_id(getattr(args, "ms_client_id", None))
    if not client_id:
        print(
            "ERROR: 缺少 Azure client ID。请先注册 Entra ID 应用，"
            "然后传入 --ms-client-id <Application (client) ID>。",
            file=sys.stderr,
        )
        return 2
    try:
        client_id = validate_client_id(client_id)
    except AuthError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    def on_code(code) -> None:
        print("请在浏览器打开：", code.verification_uri)
        print("输入代码：", code.user_code)
        if code.message:
            print(code.message)
        print("等待微软登录完成…（Ctrl+C 可取消）\n")

    try:
        account = login_device_code(
            client_id,
            HttpAuthTransport(),
            on_code=on_code,
        )
    except KeyboardInterrupt:
        print("\n已取消微软登录。", file=sys.stderr)
        return 1
    except AuthError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except LauncherError as exc:
        print(f"ERROR: 微软登录失败：{exc}", file=sys.stderr)
        return 1

    try:
        save_account(account)
        save_client_id(client_id)
    except (LauncherError, OSError) as exc:
        print(f"警告：登录成功，但无法保存令牌：{exc}", file=sys.stderr)
        print(
            "本次运行仍可使用该账户；下次启动需要重新登录。",
            file=sys.stderr,
        )
    print(f"登录成功：{account.name}（{account.uuid}）")
    print("令牌已使用 Windows DPAPI 加密保存；不会写入日志。")
    return 0


def _logout_microsoft(_args: argparse.Namespace) -> int:
    try:
        clear_saved_account()
    except LauncherError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("已删除保存的微软登录令牌。")
    return 0


def _diagnostics_cli(args: argparse.Namespace) -> int:
    if not args.game_dir and not args.crash_log:
        print(
            "ERROR: 崩溃诊断需要传入 --game-dir 或 --crash-log。",
            file=sys.stderr,
        )
        return 1
    try:
        target_game_dir: Path | None = None
        version_id = str(getattr(args, "game_version", None) or "").strip()
        required_major: int | None = getattr(args, "required_java", None)
        profile_snapshot: dict | None = None

        if args.game_dir:
            raw_dir = Path(args.game_dir).expanduser().resolve()
            if getattr(args, "game_version", None):
                root = normalize_game_root(raw_dir)
                summary = _choose_version(list_versions(root), args.game_version)
                version_id = summary.version_id
                isolated = (
                    has_isolated_game_data(summary)
                    if args.isolated is None
                    else bool(args.isolated)
                )
                target_game_dir = resolve_game_dir(root, summary, isolated)
                if required_major is None:
                    loaded = load_merged_version(root, summary)
                    required_major = required_java_major(loaded.data)
                profile, _warn = load_version_profile(summary)
                if profile.enabled:
                    profile_snapshot = profile.to_dict()
            else:
                target_game_dir = raw_dir

        cfg = load_config()
        secrets = [
            str(item)
            for item in (
                os.environ.get("CURSEFORGE_API_KEY", ""),
                os.environ.get("MC_LAUNCHER_MS_CLIENT_ID", ""),
                os.environ.get("USERNAME", ""),
                cfg.get("ms_client_id", ""),
                cfg.get("curseforge_api_key", ""),
                getattr(args, "curseforge_key", None) or "",
                getattr(args, "ms_client_id", None) or "",
            )
            if isinstance(item, str) and item.strip()
        ]
        detected_major: int | None = None
        java_text = str(getattr(args, "java", None) or "").strip()
        if java_text:
            probed = probe_java(Path(java_text))
            if probed is not None:
                detected_major = probed.major
        explicit_log = (
            Path(args.crash_log).expanduser() if getattr(args, "crash_log", None) else None
        )
        report = diagnose_crash(
            game_dir=target_game_dir,
            version_id=version_id,
            explicit_log=explicit_log,
            java_path=java_text,
            required_java_major=required_major,
            detected_java_major=detected_major,
            extra_secrets=secrets,
            username=str(getattr(args, "username", "") or ""),
        )
        if args.diagnose_crash:
            print(format_crash_report(report))
        else:
            print(f"诊断摘要：{report.summary}")
        if args.export_diagnostics:
            out_path = export_diagnostic_bundle(
                report,
                args.export_diagnostics,
                config_snapshot=cfg or None,
                profile_snapshot=profile_snapshot,
                extra_secrets=secrets,
                username=str(getattr(args, "username", "") or ""),
            )
            print(f"已导出脱敏诊断包：{out_path}")
        return 0
    except LauncherError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def _account_info(_args: argparse.Namespace) -> int:
    try:
        account = load_saved_account()
    except LauncherError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if account is None:
        print("当前未登录微软账户（使用离线账户）。")
        return 1
    remaining = int(account.expires_at - time.time())
    status = "有效" if remaining > 0 else "已过期"
    print(f"账户：{account.name}")
    print(f"UUID：{account.uuid}")
    print(f"令牌状态：{status}")
    if remaining > 0:
        print(f"剩余时间：约 {remaining // 3600} 小时 {remaining % 3600 // 60} 分钟")
    print(f"Azure client ID：{account.client_id or '（未记录）'}")
    print("令牌内容不会显示。")
    return 0


def _check_update_cli(_args: argparse.Namespace) -> int:
    result = check_for_updates(
        APP_VERSION,
        force=True,
        ignore_version=ignored_update_version(),
    )
    print(format_update_result(result))
    if result.error and not result.error.startswith("仓库暂未发布"):
        return 1
    return 0


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    if args.check_update:
        return _check_update_cli(args)
    if args.login_microsoft:
        return _login_microsoft(args)
    if args.logout_microsoft:
        return _logout_microsoft(args)
    if args.account_info:
        return _account_info(args)
    if args.diagnose_crash or args.export_diagnostics:
        return _diagnostics_cli(args)
    if args.list_remote:
        return _list_remote(args)
    if args.install:
        return _install(args)
    if args.verify:
        return _verify_installed(args)
    if args.list_versions or args.dry_run or args.profile_show:
        return _doctor(args)
    if args.game_dir:
        print(
            "Notice: --game-dir is only used with --list-versions, --dry-run, "
            "--install or --verify. Opening the UI.",
            file=sys.stderr,
        )
    try:
        from .ui import main as ui_main
    except ImportError as exc:
        print(f"ERROR: Tkinter is not available: {exc}", file=sys.stderr)
        return 1
    ui_main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
