"""Windows physical memory detection, working-set optimization, and adaptive heap recommendations.

Pure Python standard library only (``ctypes`` on Windows; no ``psutil``).
"""

from __future__ import annotations

import ctypes
import os
import time
from dataclasses import dataclass
from typing import Callable

MEMORY_ALIGN_MB = 512
AUTO_MIN_MEMORY_MB = 1024
AUTO_MAX_MEMORY_MB = 12288
MANUAL_MIN_MEMORY_MB = 512
MANUAL_MAX_MEMORY_MB = 65536
DEFAULT_FALLBACK_MEMORY_MB = 2048

_MIB = 1024 * 1024
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_PATH = 260

_PRESET_ALIASES: dict[str, str] = {
    "balanced": "g1gc",
    "modpack": "g1gc_aikar",
    "lightweight": "parallel",
}


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * _MAX_PATH),
    ]


@dataclass(frozen=True)
class SystemMemoryInfo:
    """Snapshot of physical system RAM in MiB."""

    total_mb: int
    available_mb: int

    @property
    def total_gb(self) -> float:
        return self.total_mb / 1024.0

    @property
    def available_gb(self) -> float:
        return self.available_mb / 1024.0

    def summary_text(self) -> str:
        return f"{self.total_gb:.1f} GB（可用 {self.available_gb:.1f} GB）"


@dataclass(frozen=True)
class MemoryOptimizationResult:
    """Result of safe, non-elevated Windows working-set memory trimming."""

    before: SystemMemoryInfo | None
    after: SystemMemoryInfo | None
    trimmed_processes: int = 0
    skipped_processes: int = 0
    supported: bool = True

    @property
    def reclaimed_mb(self) -> int:
        if self.before is None or self.after is None:
            return 0
        return max(0, int(self.after.available_mb) - int(self.before.available_mb))

    @property
    def reclaimed_gb(self) -> float:
        return self.reclaimed_mb / 1024.0

    def summary_text(self) -> str:
        if not self.supported:
            return "当前环境不支持物理内存整理，已保持现有内存测算。"
        if self.before is None or self.after is None:
            return "未能探测本机内存，已跳过物理内存整理。"
        if self.reclaimed_mb > 0:
            return (
                f"内存优化完成：可用内存 {self.before.available_gb:.1f} GB → "
                f"{self.after.available_gb:.1f} GB（释放约 {self.reclaimed_gb:.1f} GB）"
            )
        return (
            f"内存优化完成：可用内存保持 {self.after.available_gb:.1f} GB"
            "（系统暂无更多可释放空闲内存）"
        )


def _query_windows_memory() -> SystemMemoryInfo | None:
    if os.name != "nt":
        return None
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return None
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        ok = windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        if not ok:
            return None
        total_mb = int(status.ullTotalPhys // _MIB)
        avail_mb = int(status.ullAvailPhys // _MIB)
    except (OSError, AttributeError, ValueError):
        return None
    if total_mb <= 0:
        return None
    avail_mb = max(0, min(avail_mb, total_mb))
    return SystemMemoryInfo(total_mb=total_mb, available_mb=avail_mb)


def detect_system_memory(
    *,
    provider: Callable[[], SystemMemoryInfo | None] | None = None,
) -> SystemMemoryInfo | None:
    """Detect total and currently available physical RAM.

    Accepts an optional ``provider`` callback for deterministic testing.
    """
    fn = provider if provider is not None else _query_windows_memory
    try:
        info = fn()
    except Exception:  # noqa: BLE001
        return None
    if info is None or info.total_mb <= 0:
        return None
    avail = max(0, min(int(info.available_mb), int(info.total_mb)))
    return SystemMemoryInfo(total_mb=int(info.total_mb), available_mb=avail)


def _trim_windows_working_sets() -> tuple[int, int]:
    """Safely trim idle working sets of accessible user processes (no UAC, never kills).

    Uses documented Win32 APIs only: ``CreateToolhelp32Snapshot``, ``Process32FirstW``,
    ``Process32NextW``, ``OpenProcess``, ``psapi.EmptyWorkingSet`` (with
    ``SetProcessWorkingSetSize`` fallback), and ``CloseHandle``.
    """
    if os.name != "nt":
        raise OSError("Windows working-set trimming is only supported on Windows.")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_snapshot = kernel32.CreateToolhelp32Snapshot
    create_snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    create_snapshot.restype = ctypes.c_void_p

    process_first = kernel32.Process32FirstW
    process_first.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry32W)]
    process_first.restype = ctypes.c_int

    process_next = kernel32.Process32NextW
    process_next.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry32W)]
    process_next.restype = ctypes.c_int

    open_process = kernel32.OpenProcess
    open_process.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    open_process.restype = ctypes.c_void_p

    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int

    set_ws_size = kernel32.SetProcessWorkingSetSize
    set_ws_size.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
    set_ws_size.restype = ctypes.c_int

    empty_ws = None
    try:
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        empty_ws = psapi.EmptyWorkingSet
        empty_ws.argtypes = [ctypes.c_void_p]
        empty_ws.restype = ctypes.c_int
    except (OSError, AttributeError):
        empty_ws = None

    invalid_handle = ctypes.c_void_p(-1).value
    snapshot = create_snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == invalid_handle:
        raise OSError("CreateToolhelp32Snapshot failed.")

    trimmed = 0
    skipped = 0
    current_pid = os.getpid()
    access = _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_SET_QUOTA
    ws_empty_sentinel = ctypes.c_size_t(-1).value

    try:
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
        has_entry = bool(process_first(snapshot, ctypes.byref(entry)))
        while has_entry:
            pid = int(entry.th32ProcessID)
            if pid <= 4 or pid == current_pid:
                skipped += 1
            else:
                handle = open_process(access, 0, pid)
                if not handle:
                    skipped += 1
                else:
                    try:
                        ok = False
                        if empty_ws is not None:
                            ok = bool(empty_ws(handle))
                        if not ok:
                            ok = bool(
                                set_ws_size(handle, ws_empty_sentinel, ws_empty_sentinel)
                            )
                        if ok:
                            trimmed += 1
                        else:
                            skipped += 1
                    finally:
                        close_handle(handle)
            entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
            has_entry = bool(process_next(snapshot, ctypes.byref(entry)))
    finally:
        close_handle(snapshot)

    return trimmed, skipped


def optimize_system_memory(
    *,
    settle_seconds: float = 0.2,
    memory_provider: Callable[[], SystemMemoryInfo | None] | None = None,
    trimmer: Callable[[], tuple[int, int]] | None = None,
    sleeper: Callable[[float], None] | None = None,
) -> MemoryOptimizationResult:
    """Safely trim accessible idle working sets and re-measure available physical RAM.

    Never elevates (no UAC), never terminates processes, and silently skips
    SYSTEM / protected / inaccessible processes.
    """
    before = detect_system_memory(provider=memory_provider)
    if trimmer is None and os.name != "nt":
        return MemoryOptimizationResult(
            before=before,
            after=before,
            trimmed_processes=0,
            skipped_processes=0,
            supported=False,
        )

    trim_fn = trimmer if trimmer is not None else _trim_windows_working_sets
    try:
        trimmed, skipped = trim_fn()
    except Exception:  # noqa: BLE001
        return MemoryOptimizationResult(
            before=before,
            after=before,
            trimmed_processes=0,
            skipped_processes=0,
            supported=False,
        )

    wait = min(max(0.0, float(settle_seconds)), 2.0)
    if wait > 0:
        sleep_fn = sleeper if sleeper is not None else time.sleep
        sleep_fn(wait)

    after = detect_system_memory(provider=memory_provider)
    return MemoryOptimizationResult(
        before=before,
        after=after,
        trimmed_processes=max(0, int(trimmed)),
        skipped_processes=max(0, int(skipped)),
        supported=True,
    )


def is_modded_loader(loader: str | None) -> bool:
    """Return True when a version loader label indicates a modded environment."""
    text = str(loader or "").strip().lower()
    if not text or text in ("原版", "vanilla", "未知", "unknown"):
        return False
    return True


def reserve_memory_mb(total_mb: int) -> int:
    """Mandatory total-RAM headroom reserved for Windows and background processes."""
    if total_mb <= 8192:
        return 2048
    if total_mb <= 16384:
        return 3072
    return 4096


def available_reserve_mb(total_mb: int) -> int:
    """Soft headroom kept from currently available RAM so modded heaps aren't over-clamped."""
    if total_mb <= 8192:
        return 1536
    return 2048


def _canonical_memory_preset(preset: str | None) -> str:
    key = str(preset or "g1gc").strip().lower()
    return _PRESET_ALIASES.get(key, key)


def align_memory_mb(
    value_mb: int,
    *,
    low: int = AUTO_MIN_MEMORY_MB,
    high: int = AUTO_MAX_MEMORY_MB,
) -> int:
    """Floor a memory value to a 512 MB step and clamp within ``[low, high]``."""
    floored = (int(value_mb) // MEMORY_ALIGN_MB) * MEMORY_ALIGN_MB
    return max(low, min(high, floored))


def recommend_memory_mb(
    system_memory: SystemMemoryInfo | None = None,
    *,
    is_modded: bool = False,
    preset: str = "g1gc",
) -> int:
    """Compute a 512 MB-aligned recommended Minecraft heap size (1024–12288 MB).

    Balances four dimensions:
    1. Physical total RAM minus total-RAM safety reserve;
    2. Current available RAM minus soft available-RAM headroom (1536 / 2048 MB);
    3. Vanilla vs modded/loader version type;
    4. Active global GC preset (``g1gc``, ``g1gc_aikar``, ``zgc``, ``parallel``, ``custom``,
       plus legacy aliases ``balanced``, ``modpack``, ``lightweight``).
    """
    normalized_preset = _canonical_memory_preset(preset)

    if system_memory is None or system_memory.total_mb <= 0:
        if normalized_preset == "parallel":
            target = 2048 if is_modded else 1536
        elif normalized_preset == "g1gc_aikar":
            target = 4096 if is_modded else 3072
        elif normalized_preset == "zgc":
            target = 4096 if is_modded else 2560
        else:
            target = 3072 if is_modded else DEFAULT_FALLBACK_MEMORY_MB
        return align_memory_mb(target)

    total = max(0, int(system_memory.total_mb))
    avail = max(0, min(int(system_memory.available_mb), total))

    if total <= 4096:
        target = 2048 if is_modded else 1536
    elif total <= 8192:
        target = 3072 if is_modded else 2048
    elif total <= 16384:
        target = 6144 if is_modded else 4096
    elif total <= 32768:
        target = 8192 if is_modded else 4096
    else:
        target = 10240 if is_modded else 6144

    if normalized_preset == "parallel":
        if total <= 8192:
            target -= 1024 if is_modded else 512
        else:
            target -= 2048 if is_modded else 1536
    elif normalized_preset == "g1gc_aikar":
        target += 1024 if total <= 8192 else 2048
    elif normalized_preset == "zgc":
        if total > 8192:
            target += 1024

    total_budget = total - reserve_memory_mb(total)
    avail_budget = avail - available_reserve_mb(total)
    budget = min(total_budget, avail_budget, AUTO_MAX_MEMORY_MB)
    effective = min(target, budget)
    return align_memory_mb(
        effective, low=AUTO_MIN_MEMORY_MB, high=AUTO_MAX_MEMORY_MB
    )


def resolve_auto_memory_mb(
    *,
    auto_memory: bool,
    manual_memory_mb: int,
    system_memory: SystemMemoryInfo | None = None,
    is_modded: bool = False,
    preset: str = "g1gc",
    detect: bool = True,
) -> int:
    """Return effective memory allocation in MB for auto or manual mode."""
    if not auto_memory:
        return max(
            MANUAL_MIN_MEMORY_MB,
            min(int(manual_memory_mb), MANUAL_MAX_MEMORY_MB),
        )
    info = system_memory
    if info is None and detect:
        info = detect_system_memory()
    return recommend_memory_mb(info, is_modded=is_modded, preset=preset)


def memory_warning_text(
    memory_mb: int,
    system_memory: SystemMemoryInfo | None = None,
) -> str | None:
    """Return a gentle warning when manual memory exceeds available RAM or 12 GB."""
    value = int(memory_mb)
    if system_memory is not None and value > system_memory.available_mb:
        return (
            f"提醒：当前分配 {value} MB 超出本机可用内存"
            f"（约 {system_memory.available_mb} MB），可能导致系统内存紧张或卡顿。"
        )
    if value > AUTO_MAX_MEMORY_MB:
        return (
            f"提醒：分配超过 12 GB（{value} MB）可能增大 Java GC 停顿，建议保持在 12288 MB 以内。"
        )
    return None
