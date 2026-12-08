"""Per-version profile persistence, validation, and launch option resolution."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import LauncherError, VersionError
from .memory import (
    SystemMemoryInfo,
    recommend_memory_mb,
)
from .models import LaunchOptions, MicrosoftAccount, VersionSummary
from .safety import clamp_int as _clamp_int, is_link_like as _is_link_like, is_within

PROFILE_FILENAME = ".mc-launcher-profile.json"
PROFILE_SCHEMA = 1
MAX_PROFILE_BYTES = 64 * 1024
MIN_MEMORY_MB = 512
MAX_MEMORY_MB = 65536
MIN_RESOLUTION = 320
MAX_RESOLUTION = 7680
MAX_JVM_ARGS = 128
MAX_JVM_ARG_LENGTH = 2048

@dataclass(frozen=True)
class LaunchPreset:
    """Named global JVM / memory tuning profile."""

    id: str
    label: str
    description: str
    jvm_args: str
    min_java_major: int | None = None


DEFAULT_LAUNCH_PRESET = "g1gc"

LAUNCH_PRESETS: dict[str, LaunchPreset] = {
    "g1gc": LaunchPreset(
        id="g1gc",
        label="G1GC（默认）",
        description="通用 G1GC 参数与常规内存档位，适合原版与轻量模组（Java 8–21+ 通用）。",
        jvm_args=(
            "-XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=200 "
            "-XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC "
            "-XX:G1NewSizePercent=20 -XX:G1ReservePercent=20 "
            "-XX:G1HeapRegionSize=8M"
        ),
    ),
    "g1gc_aikar": LaunchPreset(
        id="g1gc_aikar",
        label="G1GC Aikar（大堆整合包）",
        description="Aikar 大堆优化参数与较高内存档位，适合中大型模组与整合包，减少 GC 卡顿。",
        jvm_args=(
            "-XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=200 "
            "-XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC "
            "-XX:+AlwaysPreTouch -XX:G1NewSizePercent=30 "
            "-XX:G1MaxNewSizePercent=40 -XX:G1HeapRegionSize=8M "
            "-XX:G1ReservePercent=20 -XX:InitiatingHeapOccupancyPercent=15 "
            "-XX:G1MixedGCCountTarget=4 -XX:SurvivorRatio=32"
        ),
    ),
    "zgc": LaunchPreset(
        id="zgc",
        label="ZGC（Java 21+）",
        description="分代 ZGC 极低停顿（需 Java 21+）；若当前版本实际 Java < 21 将自动安全回退到 G1GC（默认）。",
        jvm_args="-XX:+UseZGC -XX:+ZGenerational",
        min_java_major=21,
    ),
    "parallel": LaunchPreset(
        id="parallel",
        label="ParallelGC（低开销吞吐）",
        description="低额外开销吞吐型 ParallelGC 与保守内存档位，适合低配主机或纯原版。",
        jvm_args="-XX:+UseParallelGC",
    ),
    "custom": LaunchPreset(
        id="custom",
        label="自定义",
        description="使用下方手动填写的全局自定义 JVM 参数（留空表示不附加额外参数）。",
        jvm_args="",
    ),
}

LEGACY_LAUNCH_PRESET_ALIASES: dict[str, str] = {
    "balanced": "g1gc",
    "modpack": "g1gc_aikar",
    "lightweight": "parallel",
}

VALID_LAUNCH_PRESETS: tuple[str, ...] = tuple(LAUNCH_PRESETS.keys())


def normalize_launch_preset(preset: str | None) -> str:
    """Return a valid preset id, mapping legacy 0.14.0 ids and falling back to ``g1gc``."""
    key = str(preset or "").strip().lower()
    key = LEGACY_LAUNCH_PRESET_ALIASES.get(key, key)
    if key in LAUNCH_PRESETS:
        return key
    return DEFAULT_LAUNCH_PRESET


@dataclass(frozen=True)
class GlobalLaunchSettings:
    """Persisted global launch defaults (overridden by enabled VersionProfile)."""

    preset: str = DEFAULT_LAUNCH_PRESET
    auto_memory: bool = True
    global_jvm_args: str = ""
    memory_optimize_on_launch: bool = True

    def validated(self, *, strict_jvm: bool = False) -> "GlobalLaunchSettings":
        preset_id = normalize_launch_preset(self.preset)
        jvm_text = str(self.global_jvm_args or "").strip()
        if jvm_text and (preset_id == "custom" or strict_jvm):
            parse_jvm_args(jvm_text)
        return GlobalLaunchSettings(
            preset=preset_id,
            auto_memory=bool(self.auto_memory),
            global_jvm_args=jvm_text,
            memory_optimize_on_launch=bool(self.memory_optimize_on_launch),
        )


def resolve_global_jvm_args(
    global_settings: GlobalLaunchSettings,
    *,
    java_major: int | None = None,
) -> tuple[tuple[str, ...], list[str]]:
    """Resolve global preset / custom JVM flags with safe Java < 21 ZGC fallback."""
    cleaned = global_settings.validated()
    warnings: list[str] = []
    preset_info = LAUNCH_PRESETS[cleaned.preset]

    if cleaned.preset == "custom":
        return parse_jvm_args(cleaned.global_jvm_args), warnings

    if (
        cleaned.preset == "zgc"
        and preset_info.min_java_major is not None
        and java_major is not None
        and java_major < preset_info.min_java_major
    ):
        fallback = LAUNCH_PRESETS[DEFAULT_LAUNCH_PRESET]
        warnings.append(
            f"当前 Java {java_major} 低于 {preset_info.min_java_major}，"
            f"“{preset_info.label}”预设已自动安全回退为 {fallback.label} 参数。"
        )
        return parse_jvm_args(fallback.jvm_args), warnings

    return parse_jvm_args(preset_info.jvm_args), warnings


JVM_PRESETS: dict[str, str] = {
    "G1GC 推荐": (
        "-XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=200 "
        "-XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC "
        "-XX:G1NewSizePercent=30 -XX:G1MaxNewSizePercent=40 "
        "-XX:G1HeapRegionSize=8M -XX:G1ReservePercent=20"
    ),
    "ZGC (Java 21+)": "-XX:+UseZGC -XX:+ZGenerational",
}

_FORBIDDEN_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_FORBIDDEN_SERVER_CHARS = set(" \t\r\n/\\@?#;&|$`<>\"'")
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?")
_SNAPSHOT_RE = re.compile(r"^(\d{2})w(\d{2})")


def parse_jvm_args(raw: str) -> tuple[str, ...]:
    """Split custom JVM flags with Windows-path-friendly quote handling."""
    if not isinstance(raw, str):
        raise LauncherError("自定义 JVM 参数必须是字符串。")
    if "\n" in raw or "\r" in raw or "\x00" in raw or _FORBIDDEN_CONTROL_RE.search(raw):
        raise LauncherError("自定义 JVM 参数不能包含换行或控制字符。")
    text = raw.strip()
    if not text:
        return ()

    tokens: list[str] = []
    current: list[str] = []
    in_token = False
    quote: str | None = None

    for ch in text:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                current.append(ch)
            continue
        if ch in ('"', "'"):
            quote = ch
            in_token = True
            continue
        if ch in (" ", "\t"):
            if in_token:
                tokens.append("".join(current))
                current.clear()
                in_token = False
            continue
        current.append(ch)
        in_token = True

    if quote is not None:
        raise LauncherError("自定义 JVM 参数存在未闭合的引号。")
    if in_token:
        tokens.append("".join(current))

    if len(tokens) > MAX_JVM_ARGS:
        raise LauncherError(f"自定义 JVM 参数过多（最多 {MAX_JVM_ARGS} 项）。")
    for token in tokens:
        if len(token) > MAX_JVM_ARG_LENGTH:
            raise LauncherError(f"单条 JVM 参数过长（上限 {MAX_JVM_ARG_LENGTH} 字符）。")
    return tuple(tokens)


def validate_server_address(raw: str) -> tuple[str, int | None]:
    """Validate an optional ``host[:port]`` server address for quick play."""
    if not isinstance(raw, str):
        raise LauncherError("服务器地址必须是字符串。")
    text = raw.strip()
    if not text:
        return "", None
    if text.startswith("-"):
        raise LauncherError("服务器地址不能以 '-' 开头。")
    if any(ch in _FORBIDDEN_SERVER_CHARS or ord(ch) < 32 for ch in text):
        raise LauncherError(f"服务器地址包含非法字符：{text!r}")

    host = ""
    port_text = ""
    if text.startswith("["):
        end = text.find("]")
        if end <= 1:
            raise LauncherError(f"IPv6 服务器地址格式错误：{text!r}")
        host = text[1:end]
        rest = text[end + 1 :]
        if rest:
            if not rest.startswith(":"):
                raise LauncherError(f"服务器地址端口格式错误：{text!r}")
            port_text = rest[1:]
    elif ":" in text:
        if text.count(":") > 1:
            raise LauncherError("IPv6 地址请使用方括号包裹，例如 [::1]:25565。")
        host, port_text = text.split(":", 1)
    else:
        host = text

    if not host or len(host) > 253:
        raise LauncherError(f"服务器主机名无效：{text!r}")
    is_ip = False
    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        is_ip = False
    if not is_ip and not _HOSTNAME_RE.fullmatch(host):
        raise LauncherError(f"服务器主机名格式无效：{host!r}")

    port: int | None = None
    if port_text or text.endswith(":"):
        if not port_text.isdigit():
            raise LauncherError(f"服务器端口必须是 1-65535 的整数：{port_text!r}")
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise LauncherError(f"服务器端口超出范围（1-65535）：{port}")

    return host, port


def format_server_address(host: str, port: int | None) -> str:
    if not host:
        return ""
    wrapped = f"[{host}]" if ":" in host else host
    return f"{wrapped}:{port}" if port is not None else wrapped


def supports_quick_play(game_version: str) -> bool:
    """Return True for Minecraft 1.20+ (including 26.x and 23w14a+ snapshots)."""
    text = str(game_version or "").strip()
    if not text:
        return False
    match = _SEMVER_RE.match(text)
    if match:
        major = int(match.group(1))
        minor = int(match.group(2))
        return major > 1 or (major == 1 and minor >= 20)
    snap = _SNAPSHOT_RE.match(text)
    if snap:
        year = int(snap.group(1))
        week = int(snap.group(2))
        return (year, week) >= (23, 14)
    return False


@dataclass(frozen=True)
class VersionProfile:
    """Optional per-version launch configuration stored alongside version JSON."""

    enabled: bool = False
    memory_mb: int | None = None
    java_path: str = ""
    custom_jvm_args: str = ""
    custom_resolution: bool = False
    window_width: int = 854
    window_height: int = 480
    fullscreen: bool = False
    quick_play_server: str = ""

    def validated(self) -> "VersionProfile":
        mem = None
        if self.memory_mb is not None:
            if not isinstance(self.memory_mb, int) or isinstance(self.memory_mb, bool):
                raise LauncherError("版本独立内存必须是整数 MB。")
            if not MIN_MEMORY_MB <= self.memory_mb <= MAX_MEMORY_MB:
                raise LauncherError(
                    f"版本独立内存需在 {MIN_MEMORY_MB} 到 {MAX_MEMORY_MB} MB 之间。"
                )
            mem = self.memory_mb

        java_text = str(self.java_path or "").strip()
        if "\x00" in java_text or "\n" in java_text or "\r" in java_text:
            raise LauncherError("版本独立 Java 路径包含非法字符。")

        jvm_text = str(self.custom_jvm_args or "").strip()
        parse_jvm_args(jvm_text)

        width = int(self.window_width)
        height = int(self.window_height)
        if not (MIN_RESOLUTION <= width <= MAX_RESOLUTION):
            raise LauncherError(
                f"窗口宽度需在 {MIN_RESOLUTION} 到 {MAX_RESOLUTION} 之间。"
            )
        if not (MIN_RESOLUTION <= height <= MAX_RESOLUTION):
            raise LauncherError(
                f"窗口高度需在 {MIN_RESOLUTION} 到 {MAX_RESOLUTION} 之间。"
            )

        host, port = validate_server_address(str(self.quick_play_server or ""))
        server_text = format_server_address(host, port)

        return VersionProfile(
            enabled=bool(self.enabled),
            memory_mb=mem,
            java_path=java_text,
            custom_jvm_args=jvm_text,
            custom_resolution=bool(self.custom_resolution),
            window_width=width,
            window_height=height,
            fullscreen=bool(self.fullscreen),
            quick_play_server=server_text,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PROFILE_SCHEMA,
            "enabled": bool(self.enabled),
            "memory_mb": self.memory_mb,
            "java_path": self.java_path,
            "custom_jvm_args": self.custom_jvm_args,
            "custom_resolution": bool(self.custom_resolution),
            "window_width": int(self.window_width),
            "window_height": int(self.window_height),
            "fullscreen": bool(self.fullscreen),
            "quick_play_server": self.quick_play_server,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VersionProfile":
        if not isinstance(data, dict):
            raise LauncherError("版本配置格式无效。")
        schema = data.get("schema", PROFILE_SCHEMA)
        if schema != PROFILE_SCHEMA:
            raise LauncherError(f"不支持的版本配置版本：schema={schema}")

        raw_mem = data.get("memory_mb")
        memory_mb: int | None = None
        if raw_mem is not None and str(raw_mem).strip() != "":
            memory_mb = _clamp_int(
                raw_mem, default=2048, low=MIN_MEMORY_MB, high=MAX_MEMORY_MB
            )

        jvm_raw = str(data.get("custom_jvm_args", "") or "").strip()
        parse_jvm_args(jvm_raw)

        width = _clamp_int(
            data.get("window_width"), default=854, low=MIN_RESOLUTION, high=MAX_RESOLUTION
        )
        height = _clamp_int(
            data.get("window_height"), default=480, low=MIN_RESOLUTION, high=MAX_RESOLUTION
        )

        server_raw = str(data.get("quick_play_server", "") or "").strip()
        host, port = validate_server_address(server_raw)

        java_text = str(data.get("java_path", "") or "").strip()
        if "\x00" in java_text or "\n" in java_text or "\r" in java_text:
            java_text = ""

        return cls(
            enabled=bool(data.get("enabled", False)),
            memory_mb=memory_mb,
            java_path=java_text,
            custom_jvm_args=jvm_raw,
            custom_resolution=bool(data.get("custom_resolution", False)),
            window_width=width,
            window_height=height,
            fullscreen=bool(data.get("fullscreen", False)),
            quick_play_server=format_server_address(host, port),
        )

    def summary_text(self) -> str:
        if not self.enabled:
            return ""
        parts: list[str] = []
        if self.memory_mb is not None:
            parts.append(f"{self.memory_mb} MB")
        if self.java_path:
            parts.append("独立 Java")
        if self.custom_jvm_args:
            parts.append("自定义 JVM")
        if self.custom_resolution:
            parts.append(f"{self.window_width}×{self.window_height}")
        if self.fullscreen:
            parts.append("全屏")
        if self.quick_play_server:
            parts.append(f"直连 {self.quick_play_server}")
        if not parts:
            return "已启用独立配置（当前参数继承全局）"
        return "独立配置：" + " · ".join(parts)


def profile_path(summary: VersionSummary) -> Path:
    """Return the validated sidecar path inside ``summary.folder``."""
    candidate = summary.folder / PROFILE_FILENAME
    if not is_within(summary.folder, candidate):
        raise VersionError(f"版本配置路径超出版本目录：{candidate}")
    return candidate


def load_version_profile(summary: VersionSummary) -> tuple[VersionProfile, str | None]:
    """Read ``.mc-launcher-profile.json`` safely; fall back with a warning if corrupt."""
    try:
        path = profile_path(summary)
    except VersionError as exc:
        return VersionProfile(), str(exc)

    if not path.exists():
        if _is_link_like(path):
            return VersionProfile(), "版本配置文件为非法链接，已忽略。"
        return VersionProfile(), None

    if _is_link_like(path) or _is_link_like(summary.folder):
        return VersionProfile(), "拒绝读取符号链接或目录联接中的版本配置。"

    try:
        size = path.stat().st_size
    except OSError as exc:
        return VersionProfile(), f"无法读取版本配置：{exc}"
    if size > MAX_PROFILE_BYTES:
        return VersionProfile(), "版本配置文件过大，已忽略并使用全局设置。"

    try:
        raw = path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        return VersionProfile.from_dict(data), None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, LauncherError) as exc:
        return VersionProfile(), f"版本配置损坏或无效，已回退全局设置：{exc}"


def save_version_profile(summary: VersionSummary, profile: VersionProfile) -> Path:
    """Validate and atomically persist ``.mc-launcher-profile.json``."""
    if _is_link_like(summary.folder):
        raise VersionError("拒绝向符号链接或目录联接写入版本配置。")
    cleaned = profile.validated()
    path = profile_path(summary)
    if _is_link_like(path):
        raise VersionError("拒绝覆盖符号链接或目录联接版本配置。")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cleaned.to_dict(), ensure_ascii=False, indent=2)

    fd, tmp_name = tempfile.mkstemp(
        prefix=".mc-launcher-profile-", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def delete_version_profile(summary: VersionSummary) -> bool:
    """Remove ``.mc-launcher-profile.json`` safely if present."""
    path = profile_path(summary)
    if _is_link_like(path) or _is_link_like(summary.folder):
        raise VersionError("拒绝删除符号链接或目录联接。")
    if not path.exists():
        return False
    path.unlink()
    return True


def resolve_profile_launch_options(
    *,
    username: str,
    default_java_path: Path,
    default_memory_mb: int,
    isolated: bool,
    profile: VersionProfile | None = None,
    global_settings: GlobalLaunchSettings | None = None,
    java_major: int | None = None,
    system_memory: SystemMemoryInfo | None = None,
    is_modded: bool = False,
    warnings_out: list[str] | None = None,
    account: MicrosoftAccount | None = None,
    natives_dir: Path | None = None,
    check_writable: bool = True,
    override_java_path: Path | None = None,
    override_memory_mb: int | None = None,
    override_jvm_args: str | None = None,
    override_width: int | None = None,
    override_height: int | None = None,
    override_fullscreen: bool | None = None,
    override_server: str | None = None,
) -> LaunchOptions:
    """Merge global defaults/presets, enabled version profile, and explicit overrides.

    Precedence: explicit override > enabled per-version profile > global launch settings > default fallback.
    """
    active = profile if (profile is not None and profile.enabled) else VersionProfile()
    cleaned_global = global_settings.validated() if global_settings is not None else None

    if override_memory_mb is not None:
        memory_mb = override_memory_mb
    elif active.memory_mb is not None:
        memory_mb = active.memory_mb
    elif cleaned_global is not None and cleaned_global.auto_memory:
        memory_mb = recommend_memory_mb(
            system_memory,
            is_modded=is_modded,
            preset=cleaned_global.preset,
        )
    else:
        memory_mb = default_memory_mb

    if override_java_path is not None:
        java_path = override_java_path
    elif active.java_path:
        java_path = Path(active.java_path)
    else:
        java_path = default_java_path

    if override_jvm_args is not None:
        jvm_args = parse_jvm_args(override_jvm_args)
    elif active.custom_jvm_args:
        jvm_args = parse_jvm_args(active.custom_jvm_args)
    elif cleaned_global is not None:
        jvm_args, preset_warnings = resolve_global_jvm_args(
            cleaned_global, java_major=java_major
        )
        if warnings_out is not None and preset_warnings:
            warnings_out.extend(preset_warnings)
    else:
        jvm_args = ()

    has_override_res = override_width is not None or override_height is not None
    custom_resolution = has_override_res or active.custom_resolution
    width = (
        int(override_width)
        if override_width is not None
        else (active.window_width if active.custom_resolution else 854)
    )
    height = (
        int(override_height)
        if override_height is not None
        else (active.window_height if active.custom_resolution else 480)
    )
    if custom_resolution and not (
        MIN_RESOLUTION <= width <= MAX_RESOLUTION
        and MIN_RESOLUTION <= height <= MAX_RESOLUTION
    ):
        raise LauncherError(
            f"窗口分辨率宽高需在 {MIN_RESOLUTION} 到 {MAX_RESOLUTION} 之间。"
        )

    fullscreen = (
        bool(override_fullscreen)
        if override_fullscreen is not None
        else active.fullscreen
    )

    server_raw = override_server if override_server is not None else active.quick_play_server
    host, port = validate_server_address(server_raw)
    quick_play_server = format_server_address(host, port)

    return LaunchOptions(
        username=username,
        java_path=java_path,
        memory_mb=memory_mb,
        isolated=isolated,
        natives_dir=natives_dir,
        window_width=width,
        window_height=height,
        custom_resolution=custom_resolution,
        fullscreen=fullscreen,
        custom_jvm_args=jvm_args,
        quick_play_server=quick_play_server,
        check_writable=check_writable,
        account=account,
    )
