"""Crash log analysis, sensitive-data redaction, and diagnostic bundle export."""

from __future__ import annotations

import json
import os
import platform
import re
import stat
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .. import APP_NAME, APP_VERSION
from .errors import LauncherError
from .installed import scan_installed_items

MAX_READ_BYTES = 256 * 1024
MAX_EXCERPT_CHARS = 12_000
MAX_LAUNCHER_LOG_LINES = 2_000
ZERO_UUID = "00000000-0000-0000-0000-000000000000"

_USERNAME_STOPWORDS = frozenset(
    {
        "user",
        "test",
        "java",
        "main",
        "info",
        "warn",
        "error",
        "game",
        "null",
        "true",
        "false",
    }
)

_CORE_MOD_IDS = frozenset(
    {
        "minecraft",
        "java",
        "fabricloader",
        "fabric",
        "forge",
        "neoforge",
        "quilt_loader",
        "mixin",
        "unknown",
        "none",
    }
)

_SAFE_CONFIG_KEYS = (
    "version",
    "memory_mb",
    "isolated",
    "download_source",
    "download_kind",
    "download_loader",
    "download_channel",
    "deep_verify",
    "threads",
    "segments",
    "queue_concurrency",
    "account_type",
    "content_type",
    "content_source",
    "appearance_mode",
)

_REDACTED_PATH_CONFIG_KEYS = (
    "game_dir",
    "java",
    "java_runtime_dir",
)

_SEVERITY_RANK = {
    "error": 3,
    "warning": 2,
    "info": 1,
}

_SEVERITY_LABELS = {
    "error": "严重",
    "warning": "警告",
    "info": "提示",
}

_RE_CLI_SECRET = re.compile(
    r"(--(?:accessToken|clientId|clientid|xuid|uuid)(?:=|\s+))(?:\"[^\r\n\"]*\"|'[^\r\n']*'|\S+)"
)
_RE_CLI_USERNAME = re.compile(
    r"(--username(?:=|\s+))(?:\"[^\r\n\"]*\"|'[^\r\n']*'|[^\s]+)"
)
_RE_CLI_SERVER = re.compile(
    r"(--(?:quickPlayMultiplayer|server)(?:=|\s+))(?:\"[^\r\n\"]*\"|'[^\r\n']*'|[^\s]+)"
)
_RE_JSON_SECRET = re.compile(
    r'("(?:access_token|auth_access_token|refresh_token|curseforge_api_key|ms_client_id|x-api-key)"\s*:\s*")([^"]*)(")',
    re.IGNORECASE,
)
_RE_KV_SECRET = re.compile(
    r"\b(access_token|auth_access_token|refresh_token|curseforge_api_key|ms_client_id|x-api-key)(\s*[:=]\s*)([^\s,;\"']+)",
    re.IGNORECASE,
)
_RE_BEARER = re.compile(
    r"(Authorization\s*:\s*Bearer\s+|Bearer\s+)([A-Za-z0-9._\-+/=]{8,})",
    re.IGNORECASE,
)
_RE_JWT = re.compile(
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)
_RE_GUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_RE_WIN_USER_BS = re.compile(r'([A-Za-z]:\\Users\\)([^\\/:*?"<>|\r\n]+)')
_RE_WIN_USER_FS = re.compile(r'([A-Za-z]:/Users/)([^/:*?"<>|\r\n]+)')
_RE_MC_SETTING_USER = re.compile(r"(Setting user:\s+)\S+")
_RE_MC_SESSION_ID = re.compile(r"(Session ID is\s+)([^\s)]+)")
_RE_IP_CONNECTING = re.compile(r"(Connecting to\s+)(?:\d{1,3}\.){3}\d{1,3}")
_RE_IP_BRACKET = re.compile(r"(\[/)(?:\d{1,3}\.){3}\d{1,3}(:\d+\])")
_RE_IP_SERVER_KV = re.compile(r"(server=)(?:\d{1,3}\.){3}\d{1,3}", re.IGNORECASE)

_RE_CLASS_VER = re.compile(r"class file version (\d+)\.0", re.IGNORECASE)


def _is_link_like(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):  # type: ignore[attr-defined]
            return True
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _redact_guid(match: re.Match[str]) -> str:
    value = match.group(0)
    if value.lower() == ZERO_UUID:
        return value
    return "<redacted-uuid>"


def redact_text(
    text: str,
    *,
    extra_secrets: Iterable[str] = (),
    username: str = "",
) -> str:
    """Redact credentials, tokens, GUIDs, user home names, and server IPs."""
    if not text:
        return ""
    result = str(text)

    # 1. Explicit secrets supplied by caller (longest first to avoid partials).
    secrets = sorted(
        {str(s) for s in extra_secrets if isinstance(s, str) and len(s) >= 4},
        key=len,
        reverse=True,
    )
    for secret in secrets:
        result = result.replace(secret, "<redacted>")

    # 2. Structured flags, headers, tokens, GUIDs, and Windows profile paths.
    result = _RE_CLI_SECRET.sub(r"\1<redacted>", result)
    result = _RE_CLI_USERNAME.sub(r"\1<player>", result)
    result = _RE_CLI_SERVER.sub(r"\1<redacted-server>", result)
    result = _RE_JSON_SECRET.sub(r"\1<redacted>\3", result)
    result = _RE_KV_SECRET.sub(r"\1\2<redacted>", result)
    result = _RE_BEARER.sub(r"\1<redacted>", result)
    result = _RE_JWT.sub("<redacted-jwt>", result)
    result = _RE_GUID.sub(_redact_guid, result)
    result = _RE_WIN_USER_BS.sub(r"\1<user>", result)
    result = _RE_WIN_USER_FS.sub(r"\1<user>", result)
    result = _RE_MC_SETTING_USER.sub(r"\1<player>", result)
    result = _RE_MC_SESSION_ID.sub(r"\1<redacted>", result)
    result = _RE_IP_CONNECTING.sub(r"\1<redacted-ip>", result)
    result = _RE_IP_BRACKET.sub(r"\1<redacted-ip>\2", result)
    result = _RE_IP_SERVER_KV.sub(r"\1<redacted-ip>", result)

    # 3. Standalone player/Windows username after path masking.
    clean_user = username.strip()
    if len(clean_user) >= 3 and clean_user.lower() not in _USERNAME_STOPWORDS:
        user_pattern = re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(clean_user)}(?![A-Za-z0-9_])"
        )
        result = user_pattern.sub("<player>", result)

    return result


@dataclass(frozen=True)
class DiagnosisMatch:
    """One matched diagnostic cause with actionable Chinese guidance."""

    rule_id: str
    severity: str
    title: str
    explanation: str
    suggestions: tuple[str, ...]
    evidence: tuple[str, ...] = ()
    confidence: int = 50

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "title": self.title,
            "explanation": self.explanation,
            "suggestions": list(self.suggestions),
            "evidence": list(self.evidence),
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class CrashArtifacts:
    """Crash reports and log files discovered in the target game directory."""

    crash_report: Path | None = None
    hs_err_log: Path | None = None
    latest_log: Path | None = None
    debug_log: Path | None = None
    explicit_log: Path | None = None

    def available_paths(self) -> list[tuple[str, Path]]:
        items: list[tuple[str, Path]] = []
        for label, path in (
            ("指定日志", self.explicit_log),
            ("崩溃报告", self.crash_report),
            ("JVM 错误日志", self.hs_err_log),
            ("最新日志", self.latest_log),
            ("调试日志", self.debug_log),
        ):
            if path is not None:
                items.append((label, path))
        return items

    def to_dict(self) -> dict:
        def _entry(path: Path | None) -> str | None:
            if path is None:
                return None
            return redact_text(path.name if len(path.parts) <= 1 else f"{path.parent.name}/{path.name}")

        return {
            "crash_report": _entry(self.crash_report),
            "hs_err_log": _entry(self.hs_err_log),
            "latest_log": _entry(self.latest_log),
            "debug_log": _entry(self.debug_log),
            "explicit_log": _entry(self.explicit_log),
        }


@dataclass(frozen=True)
class CrashReport:
    """Complete redacted diagnostic report for a crash or manual log check."""

    exit_code: int | None
    version_id: str
    game_dir: Path | None
    java_path: str
    required_java_major: int | None
    detected_java_major: int | None
    findings: tuple[DiagnosisMatch, ...]
    suspected_mods: tuple[str, ...]
    artifacts: CrashArtifacts
    summary: str
    excerpt: str
    created_at: str

    def to_dict(self) -> dict:
        return {
            "exit_code": self.exit_code,
            "version_id": self.version_id,
            "game_dir": redact_text(str(self.game_dir)) if self.game_dir else "",
            "java_path": redact_text(self.java_path),
            "required_java_major": self.required_java_major,
            "detected_java_major": self.detected_java_major,
            "summary": redact_text(self.summary),
            "suspected_mods": list(self.suspected_mods),
            "findings": [item.to_dict() for item in self.findings],
            "artifacts": self.artifacts.to_dict(),
            "excerpt": self.excerpt,
            "created_at": self.created_at,
        }


def _newest_matching_file(
    directory: Path, pattern: str, *, since_epoch: float | None = None
) -> Path | None:
    if not directory.is_dir() or _is_link_like(directory):
        return None
    best_path: Path | None = None
    best_mtime = -1.0
    try:
        candidates = list(directory.glob(pattern))
    except OSError:
        return None
    for candidate in candidates:
        if _is_link_like(candidate):
            continue
        try:
            st = candidate.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if since_epoch is not None and st.st_mtime < (since_epoch - 5.0):
            continue
        if st.st_mtime > best_mtime:
            best_mtime = st.st_mtime
            best_path = candidate
    return best_path


def _regular_file(path: Path) -> Path | None:
    if _is_link_like(path):
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return path if stat.S_ISREG(st.st_mode) else None


def discover_crash_artifacts(
    game_dir: Path | None,
    *,
    since_epoch: float | None = None,
    explicit_log: Path | None = None,
) -> CrashArtifacts:
    """Discover crash reports and log files without following symlinks."""
    resolved_explicit: Path | None = None
    if explicit_log is not None:
        candidate = Path(explicit_log).expanduser()
        if _is_link_like(candidate):
            raise LauncherError(f"不支持读取符号链接日志文件：{candidate}")
        try:
            st = candidate.stat()
        except OSError as exc:
            raise LauncherError(f"找不到指定的崩溃或日志文件：{candidate}") from exc
        if not stat.S_ISREG(st.st_mode):
            raise LauncherError(f"指定路径不是有效文件：{candidate}")
        resolved_explicit = candidate.resolve()

    if game_dir is None:
        return CrashArtifacts(explicit_log=resolved_explicit)

    base = Path(game_dir)
    if not base.is_dir() or _is_link_like(base):
        return CrashArtifacts(explicit_log=resolved_explicit)

    crash_report = _newest_matching_file(
        base / "crash-reports", "crash-*.txt", since_epoch=since_epoch
    )
    hs_err_log = _newest_matching_file(
        base, "hs_err_pid*.log", since_epoch=since_epoch
    )
    logs_dir = base / "logs"
    latest_log: Path | None = None
    debug_log: Path | None = None
    if logs_dir.is_dir() and not _is_link_like(logs_dir):
        latest_log = _regular_file(logs_dir / "latest.log")
        debug_log = _regular_file(logs_dir / "debug.log")

    return CrashArtifacts(
        crash_report=crash_report,
        hs_err_log=hs_err_log,
        latest_log=latest_log,
        debug_log=debug_log,
        explicit_log=resolved_explicit,
    )


def _read_bounded_text(path: Path, *, max_bytes: int = MAX_READ_BYTES) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            if size <= max_bytes:
                raw = file.read()
                return raw.decode("utf-8", errors="replace")
            head_len = max_bytes // 3
            tail_len = max_bytes - head_len
            head = file.read(head_len)
            file.seek(max(0, size - tail_len))
            tail = file.read(tail_len)
        return (
            head.decode("utf-8", errors="replace")
            + "\n... [内容过长已截断] ...\n"
            + tail.decode("utf-8", errors="replace")
        )
    except OSError:
        return ""


def _add_suspected(bucket: list[str], seen: set[str], raw_name: str) -> None:
    cleaned = raw_name.strip().strip("`'\".,:;()[]")
    if not cleaned or len(cleaned) < 2:
        return
    lowered = cleaned.lower()
    if lowered in _CORE_MOD_IDS:
        return
    if lowered not in seen:
        seen.add(lowered)
        bucket.append(cleaned)


def extract_suspected_mods(text: str) -> tuple[str, ...]:
    """Extract probable mod IDs or .jar names from crash reports and logs."""
    if not text:
        return ()
    results: list[str] = []
    seen: set[str] = set()

    for match in re.finditer(r"Suspected Mods:\s*(.+)", text, re.IGNORECASE):
        raw_part = match.group(1).strip()
        if raw_part.lower() in ("none", "unknown"):
            continue
        for token in re.split(r"[,;]+", raw_part):
            # e.g. "Sodium (sodium)" or "modid"
            token = re.sub(r"\([^)]*\)", "", token).strip()
            _add_suspected(results, seen, token)

    for match in re.finditer(r"Mod File:\s*([^\r\n]+)", text, re.IGNORECASE):
        path_val = match.group(1).strip().replace("\\", "/")
        _add_suspected(results, seen, path_val.rsplit("/", 1)[-1])

    for match in re.finditer(r"Mod ID:\s*['\"]?([A-Za-z0-9_.-]+)['\"]?", text, re.IGNORECASE):
        _add_suspected(results, seen, match.group(1))

    for match in re.finditer(
        r"(?:Could not find required mod|Incompatible mods found!|Mod)\s+'([A-Za-z0-9_.+-]+)'",
        text,
        re.IGNORECASE,
    ):
        _add_suspected(results, seen, match.group(1))

    for match in re.finditer(
        r"(?:requires|needs)\s+(?:mod\s+)?['\"]?([a-z0-9_-]{2,40})['\"]?",
        text,
        re.IGNORECASE,
    ):
        _add_suspected(results, seen, match.group(1))

    for line in text.splitlines():
        if re.search(r"error|exception|caused by|failed|mixin|crash|mod", line, re.IGNORECASE):
            for jar_match in re.finditer(r"mods[\\/]([^\\/\r\n:\s]+?\.jar)", line, re.IGNORECASE):
                _add_suspected(results, seen, jar_match.group(1))

    return tuple(results[:15])


def _collect_evidence(
    lines: list[str],
    patterns: tuple[re.Pattern[str], ...],
    *,
    limit: int = 4,
    extra_secrets: Iterable[str] = (),
    username: str = "",
) -> tuple[str, ...]:
    collected: list[str] = []
    seen: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if any(pat.search(stripped) for pat in patterns):
            redacted = redact_text(
                stripped[:240], extra_secrets=extra_secrets, username=username
            )
            if redacted not in seen:
                seen.add(redacted)
                collected.append(redacted)
                if len(collected) >= limit:
                    break
    return tuple(collected)


def _evaluate_rules(
    corpus: str,
    *,
    exit_code: int | None,
    artifacts: CrashArtifacts,
    required_java_major: int | None,
    detected_java_major: int | None,
    extra_secrets: Iterable[str],
    username: str,
) -> list[DiagnosisMatch]:
    lines = corpus.splitlines()
    findings: dict[str, DiagnosisMatch] = {}

    def add(match: DiagnosisMatch) -> None:
        existing = findings.get(match.rule_id)
        if existing is None or match.confidence > existing.confidence:
            findings[match.rule_id] = match

    # 1. Java class version mismatch (UnsupportedClassVersionError)
    pat_class_ver = (
        re.compile(r"UnsupportedClassVersionError", re.IGNORECASE),
        re.compile(r"compiled by a more recent version of the Java Runtime", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_class_ver):
        needed_java: int | None = None
        m = _RE_CLASS_VER.search(corpus)
        if m:
            try:
                major = int(m.group(1)) - 44
                if 5 <= major <= 30:
                    needed_java = major
            except ValueError:
                pass
        if needed_java is not None:
            explanation = (
                f"当前选择的 Java 版本过低，无法运行需要 Java {needed_java}（class file version "
                f"{needed_java + 44}.0）编译的客户端或模组代码。"
            )
            sugg1 = f"在启动页点击「获取 Java…」安装 Java {needed_java}，或在「版本设置…」中单独指定 Java {needed_java}。"
        else:
            explanation = "当前选择的 Java 版本过低，无法加载高版本字节码（UnsupportedClassVersionError）。"
            sugg1 = "在启动页「获取 Java…」中下载对应版本的 Java（如 1.17 选 Java 16/17，1.20.5+ 选 Java 21）。"
        add(
            DiagnosisMatch(
                rule_id="java_class_version",
                severity="error",
                title=f"Java 版本过低（需 Java {needed_java}）" if needed_java else "Java 版本过低",
                explanation=explanation,
                suggestions=(
                    sugg1,
                    "不要关闭版本要求的最低 Java 主版本检查后强行启动。",
                ),
                evidence=_collect_evidence(
                    lines, pat_class_ver, extra_secrets=extra_secrets, username=username
                ),
                confidence=98,
            )
        )

    # 2. Java version too new for legacy Minecraft/Forge
    pat_java_new = (
        re.compile(r"AppClassLoader cannot be cast to class java\.net\.URLClassLoader", re.IGNORECASE),
        re.compile(r'module java\.base does not "opens"', re.IGNORECASE),
        re.compile(r"InaccessibleObjectException", re.IGNORECASE),
        re.compile(r"Cannot find class sun\.misc\.Unsafe", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_java_new):
        target_tip = (
            f"为该版本改用匹配的 Java {required_java_major}。"
            if required_java_major
            else "对 1.16.5 及更早（尤其是旧版 Forge）请改用 Java 8 或 Java 11。"
        )
        add(
            DiagnosisMatch(
                rule_id="java_version_too_new",
                severity="error",
                title="Java 版本过高，与旧版游戏/加载器不兼容",
                explanation="高版本 Java 收紧了模块封装或移除了旧式类加载器行为，导致游戏或旧版 Forge 启动失败。",
                suggestions=(
                    target_tip,
                    "可在启动页「版本设置…」中仅为此版本单独指定 Java 路径，不影响其它版本。",
                ),
                evidence=_collect_evidence(
                    lines, pat_java_new, extra_secrets=extra_secrets, username=username
                ),
                confidence=92,
            )
        )

    # 3. OutOfMemoryError / insufficient JVM memory
    pat_oom = (
        re.compile(r"OutOfMemoryError", re.IGNORECASE),
        re.compile(r"Java heap space", re.IGNORECASE),
        re.compile(r"GC overhead limit exceeded", re.IGNORECASE),
        re.compile(r"Direct buffer memory", re.IGNORECASE),
        re.compile(r"There is insufficient memory for the Java Runtime Environment", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_oom):
        add(
            DiagnosisMatch(
                rule_id="out_of_memory",
                severity="error",
                title="内存不足（OutOfMemoryError）",
                explanation="JVM 可用堆内存或本地缓冲区耗尽（常见于大型整合包、高清资源包或物理内存紧张）。",
                suggestions=(
                    "若是堆内存不足（Java heap space），请在启动页或「版本设置…」适当提高最大内存（如 4096–6144 MB）。",
                    "若是操作系统可用物理内存不足，请关闭后台占用内存较多的程序或适当降低分配内存。",
                ),
                evidence=_collect_evidence(
                    lines, pat_oom, extra_secrets=extra_secrets, username=username
                ),
                confidence=96,
            )
        )

    # 4. Fabric / Quilt mod dependency & conflict
    pat_fabric = (
        re.compile(r"Mod resolution failed", re.IGNORECASE),
        re.compile(r"Incompatible mods found!", re.IGNORECASE),
        re.compile(r"Unmet dependency listing", re.IGNORECASE),
        re.compile(r"Could not find required mod", re.IGNORECASE),
        re.compile(r"Duplicate mod", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_fabric):
        add(
            DiagnosisMatch(
                rule_id="fabric_quilt_mod_resolution",
                severity="error",
                title="Fabric / Quilt 模组依赖缺失或版本冲突",
                explanation="模组加载器在启动前校验依赖失败，通常缺少前置模组（如 Fabric API）或模组版本不匹配。",
                suggestions=(
                    "查看下方证据或崩溃日志中标出的所需模组 ID，在「内容 / 资源」页下载对应前置或匹配版本。",
                    "可在「内容 / 资源 -> 已安装管理」先禁用近期新增的冲突模组再试启动。",
                ),
                evidence=_collect_evidence(
                    lines, pat_fabric, extra_secrets=extra_secrets, username=username
                ),
                confidence=95,
            )
        )

    # 5. Forge / NeoForge mod loading errors
    pat_forge = (
        re.compile(r"ModLoadingException", re.IGNORECASE),
        re.compile(r"Missing or unsupported mandatory dependencies", re.IGNORECASE),
        re.compile(r"failed to load correctly", re.IGNORECASE),
        re.compile(r"DuplicateModsFoundException", re.IGNORECASE),
        re.compile(r"LoadingFailedException", re.IGNORECASE),
        re.compile(r"needs language provider", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_forge):
        add(
            DiagnosisMatch(
                rule_id="forge_neoforge_mod_loading",
                severity="error",
                title="Forge / NeoForge 模组加载失败",
                explanation="部分模组缺少必需前置、重复安装，或与当前 Minecraft / 加载器版本不兼容。",
                suggestions=(
                    "检查崩溃报告中指出的 modid 或 Mod File，确认已安装对应语言提供者与前置模组。",
                    "若有重复模组（DuplicateModsFoundException），在「已安装管理」中移除旧版或重复 jar。",
                ),
                evidence=_collect_evidence(
                    lines, pat_forge, extra_secrets=extra_secrets, username=username
                ),
                confidence=94,
            )
        )

    # 6. Mixin conflict
    pat_mixin = (
        re.compile(r"MixinApplyError", re.IGNORECASE),
        re.compile(r"MixinTransformerError", re.IGNORECASE),
        re.compile(r"InvalidInjectionException", re.IGNORECASE),
        re.compile(r"MixinPrepareError", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_mixin):
        add(
            DiagnosisMatch(
                rule_id="mixin_conflict",
                severity="error",
                title="模组 Mixin 注入冲突",
                explanation="两个或多个模组修改了同一段游戏代码，或某模组针对的游戏版本与当前版本不一致。",
                suggestions=(
                    "在「已安装管理」中尝试二分法禁用疑似或最近新增的优化/核心类模组定位冲突方。",
                    "检查冲突模组是否有对应当前 Minecraft 小版本的更新。",
                ),
                evidence=_collect_evidence(
                    lines, pat_mixin, extra_secrets=extra_secrets, username=username
                ),
                confidence=90,
            )
        )

    # 7. OpenGL / GPU driver crash
    pat_gl = (
        re.compile(r"GLFW error 6554[23]", re.IGNORECASE),
        re.compile(r"WGL:\s*The driver does not appear to support OpenGL", re.IGNORECASE),
        re.compile(r"Pixel format not accelerated", re.IGNORECASE),
        re.compile(r"(?:atio6axx|nvoglv64|ig\d+icd64|igxeicd64|opengl32)\.dll", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_gl):
        add(
            DiagnosisMatch(
                rule_id="opengl_graphics_driver",
                severity="error",
                title="显卡驱动 / OpenGL 初始化失败",
                explanation="图形驱动版本过旧、远程桌面/虚拟机缺乏 OpenGL 加速，或驱动与当前着色器/渲染模组冲突。",
                suggestions=(
                    "更新 NVIDIA / AMD / Intel 官方显卡驱动，并确认游戏运行在独立显卡而非受限远程会话。",
                    "若使用光影或渲染优化模组，尝试先临时关闭光影或在「已安装管理」禁用相关模组排查。",
                ),
                evidence=_collect_evidence(
                    lines, pat_gl, extra_secrets=extra_secrets, username=username
                ),
                confidence=93,
            )
        )

    # 8. Native JVM crash (hs_err / Windows access violation)
    pat_native = (
        re.compile(r"A fatal error has been detected by the Java Runtime Environment", re.IGNORECASE),
        re.compile(r"EXCEPTION_ACCESS_VIOLATION", re.IGNORECASE),
        re.compile(r"EXCEPTION_STACK_OVERFLOW", re.IGNORECASE),
    )
    native_exit_codes = {-1073741819, 3221225477, -1073740791, 3221226505}
    if (
        any(p.search(corpus) for p in pat_native)
        or artifacts.hs_err_log is not None
        or (exit_code in native_exit_codes)
    ):
        add(
            DiagnosisMatch(
                rule_id="native_jvm_crash",
                severity="error",
                title="JVM 原生层崩溃（访问冲突 / hs_err）",
                explanation="Java 虚拟机在本地库（LWJGL / 显卡驱动 / JNI 库）中发生异常终止，通常与显卡驱动、本地库或超频/硬件稳定性有关。",
                suggestions=(
                    "导出诊断包并查看其中的 hs_err.log 中 Problematic frame 字段以确认是显卡驱动还是 Java 本身。",
                    "尝试更新显卡驱动、更换官方原版 Java 运行时，或检查系统内存与硬盘健康状态。",
                ),
                evidence=_collect_evidence(
                    lines, pat_native, extra_secrets=extra_secrets, username=username
                ),
                confidence=88,
            )
        )

    # 9. Invalid JVM flags
    pat_jvm_args = (
        re.compile(r"Unrecognized VM option", re.IGNORECASE),
        re.compile(r"Could not create the Java Virtual Machine", re.IGNORECASE),
        re.compile(r"Invalid maximum heap size", re.IGNORECASE),
        re.compile(r"Improperly specified VM option", re.IGNORECASE),
        re.compile(r"Error occurred during initialization of VM", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_jvm_args):
        add(
            DiagnosisMatch(
                rule_id="jvm_args_error",
                severity="error",
                title="JVM 启动参数无效或内存设置不兼容",
                explanation="自定义 JVM 参数不被当前 Java 版本识别，或设置的内存超出系统/32位 Java 允许范围。",
                suggestions=(
                    "打开「版本设置…」检查「自定义 JVM」参数，先清空实验性参数后重试启动。",
                    "确认已使用 64 位 Java 且最大堆内存不超过本机可用物理内存。",
                ),
                evidence=_collect_evidence(
                    lines, pat_jvm_args, extra_secrets=extra_secrets, username=username
                ),
                confidence=91,
            )
        )

    # 10. File permission or lock
    pat_perm = (
        re.compile(r"AccessDeniedException", re.IGNORECASE),
        re.compile(r"Access is denied", re.IGNORECASE),
        re.compile(r"拒绝访问"),
        re.compile(r"being used by another process", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_perm):
        add(
            DiagnosisMatch(
                rule_id="file_permission_or_lock",
                severity="error",
                title="文件权限不足或被其他进程占用",
                explanation="游戏无法写入日志、存档或临时文件，常见于系统保护目录、安全软件拦截或旧进程未退出。",
                suggestions=(
                    "避免将游戏目录放在 Program Files 等受限路径，尝试将游戏放到普通用户可写目录。",
                    "确认没有残留的 javaw.exe 进程占用文件，必要时在任务管理器结束后再试。",
                ),
                evidence=_collect_evidence(
                    lines, pat_perm, extra_secrets=extra_secrets, username=username
                ),
                confidence=87,
            )
        )

    # 11. Missing or corrupt jar/libraries/natives
    pat_corrupt = (
        re.compile(r"NoClassDefFoundError", re.IGNORECASE),
        re.compile(r"ClassNotFoundException", re.IGNORECASE),
        re.compile(r"Invalid CEN header", re.IGNORECASE),
        re.compile(r"ZipException", re.IGNORECASE),
        re.compile(r"error in opening zip file", re.IGNORECASE),
        re.compile(r"VerifyError", re.IGNORECASE),
        re.compile(r"UnsatisfiedLinkError", re.IGNORECASE),
    )
    if any(p.search(corpus) for p in pat_corrupt):
        add(
            DiagnosisMatch(
                rule_id="missing_or_corrupt_files",
                severity="error",
                title="游戏核心库、模组文件缺失或损坏",
                explanation="Java 无法读取某个 jar 包或本地库，可能是下载未完整、压缩包损坏或依赖库被误删。",
                suggestions=(
                    "前往「下载 / 安装」页对当前版本执行一次「校验完整性 / 补全」修复缺失或损坏的运行库。",
                    "若错误来自某个 mod .jar（提示 Invalid CEN header / ZipException），请重新下载该模组文件。",
                ),
                evidence=_collect_evidence(
                    lines, pat_corrupt, extra_secrets=extra_secrets, username=username
                ),
                confidence=82,
            )
        )

    # 12. Context Java version mismatch
    if (
        required_java_major is not None
        and detected_java_major is not None
        and required_java_major != detected_java_major
        and (exit_code not in (None, 0) or bool(findings))
    ):
        add(
            DiagnosisMatch(
                rule_id="java_mismatch_context",
                severity="warning",
                title=f"运行 Java ({detected_java_major}) 与版本建议 ({required_java_major}) 不一致",
                explanation=(
                    f"该版本声明建议使用 Java {required_java_major}，"
                    f"而实际启动时检测到 Java {detected_java_major}。"
                ),
                suggestions=(
                    f"建议在启动页「获取 Java…」安装 Java {required_java_major}，或点击「自动检测」切换匹配路径。",
                ),
                evidence=(),
                confidence=70,
            )
        )

    ordered = sorted(
        findings.values(),
        key=lambda item: (item.confidence, _SEVERITY_RANK.get(item.severity, 0)),
        reverse=True,
    )

    if not ordered:
        if exit_code not in (None, 0):
            ordered.append(
                DiagnosisMatch(
                    rule_id="unknown_crash",
                    severity="warning",
                    title=f"游戏异常退出（退出代码 {exit_code}），未匹配到已知常见模式",
                    explanation="日志中未出现典型的 Java/模组/驱动关键字，可能是模组内部逻辑异常或输出被提前截断。",
                    suggestions=(
                        "点击下方「导出脱敏诊断包…」保存完整脱敏日志，重点查看 crash-report.txt 与 latest.log 末尾。",
                        "若近期新增了模组或刚修改「版本设置…」，可尝试禁用近期模组或恢复默认 JVM 参数后重测。",
                    ),
                    evidence=(),
                    confidence=20,
                )
            )
        else:
            ordered.append(
                DiagnosisMatch(
                    rule_id="no_crash_detected",
                    severity="info",
                    title="未在最近日志中发现明显崩溃错误",
                    explanation="当前仅对已扫描到的日志或文件做静态排查，未发现明确的异常堆栈或错误关键字。",
                    suggestions=(
                        "若仍需反馈问题或排查细节，可直接点击「导出脱敏诊断包…」将脱敏日志打包。",
                        "也可以指定具体的 crash-report 文件或 logs/debug.log 再次诊断。",
                    ),
                    evidence=(),
                    confidence=10,
                )
            )
    return ordered


def _build_excerpt(
    *,
    crash_report_text: str,
    hs_err_text: str,
    explicit_text: str,
    live_text: str,
    latest_text: str,
    findings: list[DiagnosisMatch],
    extra_secrets: Iterable[str],
    username: str,
) -> str:
    sections: list[str] = []

    evidence_lines: list[str] = []
    for item in findings[:3]:
        for line in item.evidence:
            if line not in evidence_lines:
                evidence_lines.append(line)
    if evidence_lines:
        sections.append("=== 关键异常线索 ===\n" + "\n".join(evidence_lines))

    primary_raw = crash_report_text or explicit_text or hs_err_text or live_text or latest_text
    if primary_raw:
        raw_lines = primary_raw.splitlines()
        if len(raw_lines) > 90 and not crash_report_text:
            snippet = "\n".join(raw_lines[-80:])
            header = "=== 日志末尾摘录（最近 80 行，已脱敏） ==="
        else:
            snippet = "\n".join(raw_lines[:90])
            header = "=== 崩溃 / 日志关键内容（已脱敏） ==="
        sections.append(
            header
            + "\n"
            + redact_text(snippet, extra_secrets=extra_secrets, username=username)
        )

    combined = "\n\n".join(sections).strip()
    if len(combined) > MAX_EXCERPT_CHARS:
        combined = combined[: MAX_EXCERPT_CHARS - 24] + "\n... [摘录已截断] ..."
    return combined


def diagnose_crash(
    *,
    game_dir: Path | None = None,
    exit_code: int | None = None,
    version_id: str = "",
    log_lines: Iterable[str] = (),
    since_epoch: float | None = None,
    explicit_log: Path | None = None,
    java_path: str | Path = "",
    required_java_major: int | None = None,
    detected_java_major: int | None = None,
    extra_secrets: Iterable[str] = (),
    username: str = "",
) -> CrashReport:
    """Analyze crash reports, hs_err logs, and live/saved logs into a redacted report."""
    resolved_game_dir = Path(game_dir) if game_dir is not None else None
    artifacts = discover_crash_artifacts(
        resolved_game_dir,
        since_epoch=since_epoch,
        explicit_log=explicit_log,
    )

    explicit_text = _read_bounded_text(artifacts.explicit_log) if artifacts.explicit_log else ""
    crash_report_text = _read_bounded_text(artifacts.crash_report) if artifacts.crash_report else ""
    hs_err_text = _read_bounded_text(artifacts.hs_err_log) if artifacts.hs_err_log else ""

    live_list = [str(line).rstrip("\r\n") for line in log_lines if str(line).strip()]
    live_text = "\n".join(live_list)

    latest_text = ""
    if artifacts.latest_log is not None:
        include_latest = True
        if since_epoch is not None and live_list:
            try:
                if artifacts.latest_log.stat().st_mtime < (since_epoch - 5.0):
                    include_latest = False
            except OSError:
                include_latest = False
        if include_latest:
            latest_text = _read_bounded_text(artifacts.latest_log)

    corpus_parts = [
        part
        for part in (explicit_text, crash_report_text, hs_err_text, live_text, latest_text)
        if part
    ]
    corpus = "\n".join(corpus_parts)

    findings = _evaluate_rules(
        corpus,
        exit_code=exit_code,
        artifacts=artifacts,
        required_java_major=required_java_major,
        detected_java_major=detected_java_major,
        extra_secrets=extra_secrets,
        username=username,
    )
    suspected_mods = extract_suspected_mods(corpus)
    excerpt = _build_excerpt(
        crash_report_text=crash_report_text,
        hs_err_text=hs_err_text,
        explicit_text=explicit_text,
        live_text=live_text,
        latest_text=latest_text,
        findings=findings,
        extra_secrets=extra_secrets,
        username=username,
    )

    top = findings[0]
    if exit_code not in (None, 0) and str(exit_code) not in top.title:
        summary = f"{top.title}（退出代码 {exit_code}）"
    else:
        summary = top.title

    return CrashReport(
        exit_code=exit_code,
        version_id=str(version_id or ""),
        game_dir=resolved_game_dir,
        java_path=redact_text(str(java_path or ""), extra_secrets=extra_secrets, username=username),
        required_java_major=required_java_major,
        detected_java_major=detected_java_major,
        findings=tuple(findings),
        suspected_mods=suspected_mods,
        artifacts=artifacts,
        summary=redact_text(summary, extra_secrets=extra_secrets, username=username),
        excerpt=excerpt,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def format_crash_report(report: CrashReport) -> str:
    """Format a human-readable Chinese plain-text diagnostic report."""
    lines: list[str] = [
        f"=== {APP_NAME} 崩溃诊断报告 ===",
        f"诊断结论：{report.summary}",
    ]
    if report.version_id:
        lines.append(f"游戏版本：{report.version_id}")
    if report.exit_code is not None:
        lines.append(f"退出代码：{report.exit_code}")
    if report.detected_java_major or report.required_java_major:
        lines.append(
            f"Java 环境：当前 {report.detected_java_major or '未知'} / 建议 {report.required_java_major or '未知'}"
        )
    if report.java_path:
        lines.append(f"Java 路径：{report.java_path}")
    if report.game_dir is not None:
        lines.append(f"游戏目录：{redact_text(str(report.game_dir))}")
    lines.append("隐私说明：报告及日志摘录已自动脱敏（移除令牌 / UUID / 用户名 / 连接地址）。")

    if report.suspected_mods:
        lines.append("")
        lines.append("疑似涉及模组：" + "、".join(report.suspected_mods))

    lines.append("")
    lines.append("排查发现与建议：")
    for idx, finding in enumerate(report.findings, start=1):
        sev = _SEVERITY_LABELS.get(finding.severity, finding.severity)
        lines.append(f"{idx}. [{sev}] {finding.title}")
        lines.append(f"   原因说明：{finding.explanation}")
        for s_idx, tip in enumerate(finding.suggestions, start=1):
            lines.append(f"   建议 {s_idx}：{tip}")
        if finding.evidence:
            lines.append("   关键证据：")
            for ev in finding.evidence:
                lines.append(f"     - {ev}")

    available = report.artifacts.available_paths()
    if available:
        lines.append("")
        lines.append("关联日志文件：")
        for label, path in available:
            lines.append(f"  - {label}：{redact_text(str(path))}")

    return "\n".join(lines)


def sanitize_config_snapshot(
    config: dict | None,
    *,
    extra_secrets: Iterable[str] = (),
    username: str = "",
) -> dict:
    """Allowlist safe config fields and redact path strings for diagnostic export."""
    if not isinstance(config, dict):
        return {}
    sanitized: dict[str, object] = {}
    for key in _SAFE_CONFIG_KEYS:
        if key in config:
            val = config[key]
            if isinstance(val, str):
                sanitized[key] = redact_text(
                    val, extra_secrets=extra_secrets, username=username
                )
            elif isinstance(val, (bool, int, float)) or val is None:
                sanitized[key] = val
    for key in _REDACTED_PATH_CONFIG_KEYS:
        raw = config.get(key)
        if isinstance(raw, str) and raw.strip():
            sanitized[key] = redact_text(
                raw, extra_secrets=extra_secrets, username=username
            )
    return sanitized


def _installed_mods_summary(game_dir: Path | None) -> list[dict]:
    if game_dir is None or not game_dir.is_dir():
        return []
    try:
        items = scan_installed_items(game_dir, "mod")
    except LauncherError:
        return []
    return [
        {
            "filename": item.filename,
            "enabled": item.enabled,
            "size_bytes": item.size_bytes,
            "source": item.source,
            "title": item.title,
            "version_number": item.version_number,
        }
        for item in items
    ]


def export_diagnostic_bundle(
    report: CrashReport,
    destination: str | Path,
    *,
    launcher_log_lines: Iterable[str] = (),
    config_snapshot: dict | None = None,
    profile_snapshot: dict | None = None,
    extra_secrets: Iterable[str] = (),
    username: str = "",
) -> Path:
    """Atomically write a redacted ZIP diagnostic bundle to ``destination``."""
    dest = Path(destination).expanduser()
    if dest.suffix.lower() != ".zip":
        dest = dest.with_name(dest.name + ".zip")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp")

    env_payload = {
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "os": platform.platform(),
        "machine": platform.machine(),
        "python_version": sys.version.split()[0],
        "version_id": report.version_id,
        "exit_code": report.exit_code,
        "java_path": redact_text(
            report.java_path, extra_secrets=extra_secrets, username=username
        ),
        "required_java_major": report.required_java_major,
        "detected_java_major": report.detected_java_major,
        "installed_mods": _installed_mods_summary(report.game_dir),
    }

    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("diagnosis.txt", format_crash_report(report).encode("utf-8"))
            zf.writestr(
                "diagnosis.json",
                json.dumps(report.to_dict(), ensure_ascii=False, indent=2).encode("utf-8"),
            )
            zf.writestr(
                "environment.json",
                json.dumps(env_payload, ensure_ascii=False, indent=2).encode("utf-8"),
            )
            if config_snapshot is not None:
                clean_cfg = sanitize_config_snapshot(
                    config_snapshot, extra_secrets=extra_secrets, username=username
                )
                zf.writestr(
                    "config-redacted.json",
                    json.dumps(clean_cfg, ensure_ascii=False, indent=2).encode("utf-8"),
                )
            if profile_snapshot is not None:
                raw_prof = json.dumps(profile_snapshot, ensure_ascii=False, indent=2)
                zf.writestr(
                    "profile-redacted.json",
                    redact_text(
                        raw_prof, extra_secrets=extra_secrets, username=username
                    ).encode("utf-8"),
                )

            log_list = [str(line).rstrip("\r\n") for line in launcher_log_lines if str(line).strip()]
            if log_list:
                tail = "\n".join(log_list[-MAX_LAUNCHER_LOG_LINES:])
                zf.writestr(
                    "launcher-log.txt",
                    redact_text(
                        tail, extra_secrets=extra_secrets, username=username
                    ).encode("utf-8"),
                )

            artifact_entries = (
                ("crash-report.txt", report.artifacts.crash_report),
                ("hs_err.log", report.artifacts.hs_err_log),
                ("latest.log", report.artifacts.latest_log),
                ("debug-tail.log", report.artifacts.debug_log),
                ("explicit-log.txt", report.artifacts.explicit_log),
            )
            for arc_name, path in artifact_entries:
                if path is None:
                    continue
                content = _read_bounded_text(path)
                if not content:
                    continue
                zf.writestr(
                    arc_name,
                    redact_text(
                        content, extra_secrets=extra_secrets, username=username
                    ).encode("utf-8"),
                )
        os.replace(tmp, dest)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise LauncherError(f"无法导出诊断包：{dest}\n{exc}") from exc
    return dest
