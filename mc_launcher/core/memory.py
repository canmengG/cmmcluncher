"""Windows physical memory detection and adaptive Minecraft heap recommendations.

Pure Python standard library only (``ctypes`` on Windows; no ``psutil``).
"""

from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass
from typing import Callable

MEMORY_ALIGN_MB = 512
AUTO_MIN_MEMORY_MB = 1024
AUTO_MAX_MEMORY_MB = 12288
MANUAL_MIN_MEMORY_MB = 512
MANUAL_MAX_MEMORY_MB = 65536
DEFAULT_FALLBACK_MEMORY_MB = 2048

_MIB = 1024 * 1024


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


def is_modded_loader(loader: str | None) -> bool:
    """Return True when a version loader label indicates a modded environment."""
    text = str(loader or "").strip().lower()
    if not text or text in ("原版", "vanilla", "未知", "unknown"):
        return False
    return True


def reserve_memory_mb(total_mb: int) -> int:
    """Mandatory RAM headroom reserved for Windows and background processes."""
    if total_mb <= 8192:
        return 2048
    if total_mb <= 16384:
        return 3072
    return 4096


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
    preset: str = "balanced",
) -> int:
    """Compute a 512 MB-aligned recommended Minecraft heap size (1024–12288 MB).

    Balances four dimensions:
    1. Physical total RAM;
    2. Current available RAM minus mandatory OS headroom;
    3. Vanilla vs modded/loader version type;
    4. Active global launch preset (``lightweight``, ``balanced``, ``modpack``, ``zgc``, ``custom``).
    """
    normalized_preset = str(preset or "balanced").strip().lower()

    if system_memory is None or system_memory.total_mb <= 0:
        if normalized_preset == "lightweight":
            target = 2048 if is_modded else 1536
        elif normalized_preset == "modpack":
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

    if normalized_preset == "lightweight":
        if total <= 8192:
            target -= 1024 if is_modded else 512
        else:
            target -= 2048 if is_modded else 1536
    elif normalized_preset == "modpack":
        target += 1024 if total <= 8192 else 2048
    elif normalized_preset == "zgc":
        if total > 8192:
            target += 1024

    reserve = reserve_memory_mb(total)
    budget = min(total - reserve, avail - reserve, AUTO_MAX_MEMORY_MB)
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
    preset: str = "balanced",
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
