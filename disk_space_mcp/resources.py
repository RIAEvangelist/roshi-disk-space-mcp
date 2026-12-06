"""Resource-safe hardware budgeting, CPU priority/affinity backstops, and RAM headroom gating.

Implements Roshi's System Resource Guardrails (`gentle`, `balanced`, `max`) using pure Python stdlib
with optional `psutil` enhancement when available.
"""

from __future__ import annotations

import ctypes
import gc
import os
import sys
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ResourceBudget:
    profile: str
    logical_cores: int
    worker_threads: int
    allowed_core_ids: tuple[int, ...]
    min_free_ram_pct: float
    min_free_ram_gb: float
    yield_every_dirs: int
    yield_sleep_s: float
    idle_priority: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "logical_cores": self.logical_cores,
            "worker_threads": self.worker_threads,
            "allowed_core_count": len(self.allowed_core_ids),
            "min_free_ram_pct": self.min_free_ram_pct,
            "min_free_ram_gb": self.min_free_ram_gb,
            "idle_priority": self.idle_priority,
        }


def compute_resource_budget(profile: str = "balanced") -> ResourceBudget:
    """Compute a conservative, desktop-friendly resource budget for disk scanning."""
    prof = (profile or "balanced").strip().lower()
    if prof not in ("gentle", "balanced", "max"):
        prof = "balanced"

    cores = max(1, os.cpu_count() or 4)

    if prof == "gentle":
        cap = max(1, int(cores * 0.25))
        if cores >= 16:
            cap = min(cap, max(1, cores - 6))
        elif cores >= 8:
            cap = min(cap, max(1, cores - 4))
        workers = min(2, cap)
        min_pct, min_gb = 25.0, 4.0
        yield_dirs, yield_s, idle = 60, 0.004, True
    elif prof == "max":
        cap = max(1, int(cores * 0.80))
        if cores >= 4:
            cap = min(cap, cores - 2)
        workers = min(16, max(4, cap))
        min_pct, min_gb = 12.0, 2.0
        yield_dirs, yield_s, idle = 1200, 0.0, False
    else:  # balanced (default)
        cap = max(1, int(cores * 0.45))
        if cores >= 8:
            cap = min(cap, cores - 4)
        elif cores >= 4:
            cap = min(cap, cores - 2)
        workers = min(6, max(2, cap // 2)) if cores >= 4 else 1
        min_pct, min_gb = 20.0, 4.0
        yield_dirs, yield_s, idle = 280, 0.0005, False

    allowed = tuple(range(max(1, min(cap, cores))))
    return ResourceBudget(
        profile=prof,
        logical_cores=cores,
        worker_threads=max(1, workers),
        allowed_core_ids=allowed,
        min_free_ram_pct=min_pct,
        min_free_ram_gb=min_gb,
        yield_every_dirs=yield_dirs,
        yield_sleep_s=yield_s,
        idle_priority=idle,
    )


def get_memory_snapshot() -> dict[str, Any]:
    """Return physical RAM usage without requiring third-party packages."""
    try:
        import psutil  # type: ignore[import-not-found]

        vm = psutil.virtual_memory()
        return {
            "total_bytes": int(vm.total),
            "available_bytes": int(vm.available),
            "used_pct": round(float(vm.percent), 1),
            "free_pct": round(100.0 - float(vm.percent), 1),
            "available_gb": round(float(vm.available) / (1024 ** 3), 2),
        }
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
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

            ms = MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                total = int(ms.ullTotalPhys)
                avail = int(ms.ullAvailPhys)
                used_pct = round(100.0 * (1.0 - (avail / total)), 1) if total > 0 else 0.0
                return {
                    "total_bytes": total,
                    "available_bytes": avail,
                    "used_pct": used_pct,
                    "free_pct": round(100.0 - used_pct, 1),
                    "available_gb": round(avail / (1024 ** 3), 2),
                }
        except Exception:
            pass
    else:
        try:
            meminfo: dict[str, int] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split(":")
                    if len(parts) == 2:
                        val = parts[1].strip().split()[0]
                        if val.isdigit():
                            meminfo[parts[0].strip()] = int(val) * 1024
            total = meminfo.get("MemTotal", 0)
            avail = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
            if total > 0:
                used_pct = round(100.0 * (1.0 - (avail / total)), 1)
                return {
                    "total_bytes": total,
                    "available_bytes": avail,
                    "used_pct": used_pct,
                    "free_pct": round(100.0 - used_pct, 1),
                    "available_gb": round(avail / (1024 ** 3), 2),
                }
        except Exception:
            pass

    return {
        "total_bytes": 0,
        "available_bytes": 0,
        "used_pct": 0.0,
        "free_pct": 100.0,
        "available_gb": 0.0,
    }


def apply_low_priority(budget: ResourceBudget) -> None:
    """Lower OS scheduling priority (best-effort) so scans never stutter desktop UI."""
    try:
        if os.name == "nt":
            prio = 0x00000040 if budget.idle_priority else 0x00004000  # IDLE vs BELOW_NORMAL
            h = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.kernel32.SetPriorityClass(h, prio)
        else:
            os.nice(15 if budget.idle_priority else 10)
    except Exception:
        pass


def wait_for_ram_headroom(budget: ResourceBudget, max_wait_s: float = 8.0) -> dict[str, Any]:
    """Pause briefly and collect garbage if free RAM dips below the budget floor."""
    snap = get_memory_snapshot()
    if snap["total_bytes"] <= 0:
        return snap
    deadline = time.monotonic() + max_wait_s
    while time.monotonic() < deadline:
        if snap["free_pct"] >= budget.min_free_ram_pct and snap["available_gb"] >= budget.min_free_ram_gb:
            return snap
        gc.collect()
        time.sleep(0.35)
        snap = get_memory_snapshot()
    return snap
