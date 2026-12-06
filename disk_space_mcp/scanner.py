"""Ultra-lite, offline, resource-safe disk volume inspector, directory scanner & duplicate finder.

Zero third-party dependencies — uses `os.scandir`, Win32 `kernel32` volume APIs (with POSIX
mount fallbacks), bounded threading, symlink/junction loop protection, and RAM headroom gating.
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import os
import shutil
import stat
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .resources import (
    ResourceBudget,
    apply_low_priority,
    compute_resource_budget,
    get_memory_snapshot,
    wait_for_ram_headroom,
)
from .store import ScanStore, _norm_path, _path_key, format_bytes

# Fast O(1) extension -> category map
EXT_CATEGORY: dict[str, str] = {}
for _cat, _exts in {
    "video": (".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".flv", ".m4v", ".ts", ".mpg", ".mpeg"),
    "audio": (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".aiff"),
    "images": (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".heic", ".svg", ".raw", ".cr2", ".nef", ".psd", ".ico"),
    "archives": (".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".cab"),
    "models_data": (".gguf", ".safetensors", ".onnx", ".pt", ".pth", ".ckpt", ".bin", ".parquet", ".arrow", ".h5", ".hdf5", ".npz", ".npy", ".db", ".sqlite", ".sqlite3", ".csv", ".tsv", ".jsonl"),
    "disk_images": (".iso", ".img", ".vhd", ".vhdx", ".vmdk", ".ova", ".ovf", ".qcow2", ".dmg"),
    "code_deps": (".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".c", ".cpp", ".h", ".hpp", ".cs", ".rb", ".php", ".html", ".css", ".scss", ".json", ".yaml", ".yml", ".toml", ".xml", ".md", ".sh", ".ps1", ".bat", ".whl", ".jar", ".pyc", ".pyd", ".map"),
    "documents": (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".rtf", ".odt", ".ods", ".epub", ".pages"),
    "apps_bin": (".exe", ".dll", ".msi", ".msix", ".appx", ".so", ".dylib", ".deb", ".rpm", ".apk", ".ipa", ".sys", ".lib", ".pdb"),
    "logs_temp": (".log", ".tmp", ".temp", ".bak", ".old", ".dmp", ".swp", ".cache"),
}.items():
    for _e in _exts:
        EXT_CATEGORY[_e] = _cat

CATEGORY_META: dict[str, dict[str, str]] = {
    "video": {"label": "Video & Media", "color": "#f472b6"},
    "models_data": {"label": "AI Models & Data", "color": "#a78bfa"},
    "disk_images": {"label": "Disk Images & VMs", "color": "#fb7185"},
    "archives": {"label": "Archives & Bundles", "color": "#fbbf24"},
    "apps_bin": {"label": "Apps & Binaries", "color": "#38bdf8"},
    "code_deps": {"label": "Code & Packages", "color": "#34d399"},
    "images": {"label": "Images & Graphics", "color": "#22d3ee"},
    "audio": {"label": "Audio & Recordings", "color": "#c084fc"},
    "documents": {"label": "Documents & PDFs", "color": "#d4a853"},
    "logs_temp": {"label": "Logs, Dumps & Temp", "color": "#fb923c"},
    "other": {"label": "Other Files", "color": "#94a3b8"},
}

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


def classify_extension(ext: str) -> str:
    return EXT_CATEGORY.get((ext or "").lower(), "other")


def _is_reparse_or_symlink(entry: os.DirEntry[str], st: os.stat_result | None = None) -> bool:
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True
    if os.name == "nt":
        attrs = getattr(st, "st_file_attributes", 0) if st is not None else 0
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            return True
    return False


def list_volumes() -> list[dict[str, Any]]:
    """List mounted drives/volumes with live free/used/total telemetry using stdlib only."""
    volumes: list[dict[str, Any]] = []

    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        bitmask = kernel32.GetLogicalDrives()
        drive_types = {
            0: "unknown",
            1: "no_root",
            2: "removable",
            3: "fixed",
            4: "network",
            5: "cdrom",
            6: "ramdisk",
        }
        for i in range(26):
            if not (bitmask & (1 << i)):
                continue
            letter = chr(ord("A") + i)
            root = f"{letter}:\\"
            dtype_code = int(kernel32.GetDriveTypeW(root))
            dtype = drive_types.get(dtype_code, "unknown")
            if dtype in ("cdrom", "no_root"):
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            label_buf = ctypes.create_unicode_buffer(256)
            fs_buf = ctypes.create_unicode_buffer(256)
            serial = ctypes.c_ulong(0)
            max_comp = ctypes.c_ulong(0)
            flags = ctypes.c_ulong(0)
            label, fs_name = "", ""
            try:
                if kernel32.GetVolumeInformationW(
                    root,
                    label_buf,
                    len(label_buf),
                    ctypes.byref(serial),
                    ctypes.byref(max_comp),
                    ctypes.byref(flags),
                    fs_buf,
                    len(fs_buf),
                ):
                    label = label_buf.value
                    fs_name = fs_buf.value
            except Exception:
                pass
            pct = round((usage.used / usage.total) * 100.0, 1) if usage.total > 0 else 0.0
            volumes.append(
                {
                    "id": letter,
                    "mount": root,
                    "label": label or f"Local Disk ({letter}:)",
                    "fstype": fs_name or "NTFS",
                    "drive_type": dtype,
                    "total_bytes": int(usage.total),
                    "used_bytes": int(usage.used),
                    "free_bytes": int(usage.free),
                    "total_human": format_bytes(usage.total),
                    "used_human": format_bytes(usage.used),
                    "free_human": format_bytes(usage.free),
                    "used_pct": pct,
                    "health": "critical" if pct >= 90 else ("warn" if pct >= 78 else "healthy"),
                }
            )
    else:
        seen_devs: set[int] = set()
        candidates: list[tuple[str, str]] = [("/", "root")]
        if Path("/proc/mounts").exists():
            try:
                skip_fs = {"proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "overlay", "squashfs", "autofs", "mqueue", "hugetlbfs", "debugfs", "tracefs", "fusectl", "securityfs", "pstore"}
                for line in Path("/proc/mounts").read_text(encoding="utf-8", errors="ignore").splitlines():
                    parts = line.split()
                    if len(parts) >= 3 and parts[2] not in skip_fs and parts[1].startswith("/"):
                        candidates.append((parts[1], parts[2]))
            except OSError:
                pass
        elif sys.platform == "darwin":
            vols_dir = Path("/Volumes")
            if vols_dir.exists():
                for child in vols_dir.iterdir():
                    if child.is_dir():
                        candidates.append((str(child), "apfs"))

        for mount, fstype in candidates:
            try:
                st = os.stat(mount)
                if st.st_dev in seen_devs:
                    continue
                seen_devs.add(st.st_dev)
                usage = shutil.disk_usage(mount)
                if usage.total <= 0:
                    continue
            except OSError:
                continue
            pct = round((usage.used / usage.total) * 100.0, 1)
            volumes.append(
                {
                    "id": mount,
                    "mount": mount,
                    "label": "System Root" if mount == "/" else Path(mount).name,
                    "fstype": fstype,
                    "drive_type": "fixed",
                    "total_bytes": int(usage.total),
                    "used_bytes": int(usage.used),
                    "free_bytes": int(usage.free),
                    "total_human": format_bytes(usage.total),
                    "used_human": format_bytes(usage.used),
                    "free_human": format_bytes(usage.free),
                    "used_pct": pct,
                    "health": "critical" if pct >= 90 else ("warn" if pct >= 78 else "healthy"),
                }
            )

    return volumes


@dataclass
class _NodeBuild:
    node_id: int
    parent_id: int | None
    path: str
    path_key: str
    name: str
    is_dir: bool
    size_bytes: int = 0
    own_bytes: int = 0
    file_count: int = 0
    dir_count: int = 0
    ext: str = ""
    category: str = "other"
    mtime: float = 0.0
    depth: int = 0


@dataclass
class LiveScanState:
    scan_id: str
    root_path: str
    resource_profile: str
    max_depth: int
    budget: ResourceBudget
    status: str = "running"
    started_at: float = field(default_factory=time.monotonic)
    elapsed_offset: float = 0.0
    files_scanned: int = 0
    dirs_scanned: int = 0
    bytes_scanned: int = 0
    inaccessible_count: int = 0
    pending_dirs_count: int = 0
    checkpoint_count: int = 0
    volume_used_bytes: int = 0
    is_volume_root: bool = False
    baseline_bytes: int = 0
    baseline_files: int = 0
    baseline_dirs: int = 0
    has_baseline: bool = False
    accessible_ratio: float = 1.0
    dynamic_expected_bytes: int = 0
    dynamic_expected_files: int = 0
    dynamic_expected_dirs: int = 0
    walk_finished_elapsed: float | None = None
    walk_final_fps: float = 0.0
    walk_final_bps: float = 0.0
    finalize_phase: str = ""
    finalize_done: int = 0
    finalize_total: int = 0
    current_path: str = ""
    error: str = ""
    pause_event: threading.Event = field(default_factory=threading.Event)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    _notify_budget_cb: Any = None
    _live_explore_cb: Any = None
    _rate_samples: deque[tuple[float, int, int]] = field(default_factory=lambda: deque(maxlen=24))
    _ema_expected_files: float = 0.0
    _ema_expected_bytes: float = 0.0

    def freeze_walk_metrics(self) -> None:
        """Freeze walking elapsed time & throughput the moment directory walking finishes."""
        if self.walk_finished_elapsed is None:
            w_elapsed = max(0.01, self.elapsed_offset + (time.monotonic() - self.started_at))
            self.walk_finished_elapsed = w_elapsed
            self.walk_final_fps = self.files_scanned / w_elapsed
            self.walk_final_bps = self.bytes_scanned / w_elapsed

    def to_dict(self) -> dict[str, Any]:
        now_mono = time.monotonic()
        total_elapsed = max(0.01, self.elapsed_offset + (now_mono - self.started_at))
        mem = get_memory_snapshot()

        # Throughput: rolling 2-3s rate while actively walking; frozen final walk rate during finalizing/completed
        if self.walk_finished_elapsed is not None or self.status in ("finalizing", "completed"):
            walk_elapsed = max(0.01, self.walk_finished_elapsed or total_elapsed)
            avg_fps = self.walk_final_fps if self.walk_finished_elapsed is not None else (self.files_scanned / walk_elapsed)
            avg_bps = self.walk_final_bps if self.walk_finished_elapsed is not None else (self.bytes_scanned / walk_elapsed)
            cur_fps = avg_fps
            cur_bps = avg_bps
        else:
            walk_elapsed = total_elapsed
            avg_fps = self.files_scanned / walk_elapsed
            avg_bps = self.bytes_scanned / walk_elapsed
            if not self._rate_samples or (now_mono - self._rate_samples[-1][0]) >= 0.35:
                self._rate_samples.append((now_mono, self.files_scanned, self.bytes_scanned))
            while len(self._rate_samples) > 2 and (now_mono - self._rate_samples[0][0]) > 3.5:
                self._rate_samples.popleft()
            ref_t, ref_f, ref_b = self._rate_samples[0]
            dt = now_mono - ref_t
            if dt >= 0.65:
                cur_fps = max(0.0, (self.files_scanned - ref_f) / dt)
                cur_bps = max(0.0, (self.bytes_scanned - ref_b) / dt)
            else:
                cur_fps = avg_fps
                cur_bps = avg_bps

        # Dynamic expected base reconciliation (bytes + files + dirs)
        if self.status in ("finalizing", "completed"):
            exp_bytes = self.bytes_scanned if self.bytes_scanned > 0 else self.baseline_bytes
            exp_files = self.files_scanned if self.files_scanned > 0 else self.baseline_files
            exp_dirs = self.dirs_scanned if self.dirs_scanned > 0 else self.baseline_dirs
            bytes_pct = 100.0
            files_pct = 100.0
            dir_pct = 100.0
            walk_pct = 100.0
            if self.status == "completed" or self.finalize_phase == "done":
                fin_pct = 100.0
            elif self.finalize_phase == "save_dirs":
                fin_pct = 35.0 + 62.0 * (self.finalize_done / max(1, self.finalize_total))
            elif self.finalize_phase == "flush_nodes":
                fin_pct = 15.0 + 20.0 * (self.finalize_done / max(1, self.finalize_total))
            elif self.finalize_phase == "rollup":
                fin_pct = 15.0
            else:
                fin_pct = 8.0
            fin_pct = round(min(100.0, max(0.0, fin_pct)), 1)
            progress_pct = fin_pct
            base_adjusted = bool(
                self.has_baseline
                and (
                    (self.baseline_bytes > 0 and self.bytes_scanned != self.baseline_bytes)
                    or (self.baseline_files > 0 and self.files_scanned != self.baseline_files)
                )
            )
        else:
            eff_dirs = max(1, self.dirs_scanned)
            avg_f_per_d = self.files_scanned / eff_dirs
            avg_b_per_f = self.bytes_scanned / max(1, self.files_scanned)
            rem_est_files = int(self.pending_dirs_count * max(1.0, avg_f_per_d))
            rem_est_bytes = int(rem_est_files * max(4096.0, avg_b_per_f))

            # Expected bytes base (updates upward dynamically when reality exceeds prior baseline/volume)
            seed_b = self.baseline_bytes if self.has_baseline and self.baseline_bytes > 0 else (
                self.volume_used_bytes if self.is_volume_root and self.volume_used_bytes > 0 else 0
            )
            base_b = max(seed_b, self.dynamic_expected_bytes)
            if base_b > 0:
                if self.bytes_scanned >= int(base_b * 0.985) and self.pending_dirs_count > 0:
                    bumped_b = self.bytes_scanned + max(rem_est_bytes, int(self.bytes_scanned * 0.015), 1024 * 1024)
                    base_b = max(base_b, bumped_b)
                elif self.bytes_scanned > base_b:
                    base_b = self.bytes_scanned
                self.dynamic_expected_bytes = max(self.dynamic_expected_bytes, base_b)
                exp_bytes = self.dynamic_expected_bytes
            else:
                raw_b = self.bytes_scanned + rem_est_bytes
                self._ema_expected_bytes = float(raw_b) if self._ema_expected_bytes <= 0 else (0.35 * raw_b + 0.65 * self._ema_expected_bytes)
                exp_bytes = max(self.bytes_scanned, int(self._ema_expected_bytes))

            # Expected files base (reconciled against disk-bytes progress and dynamically raised as needed)
            base_f = max(self.baseline_files, self.dynamic_expected_files)
            if self.has_baseline and base_f > 0:
                if self.files_scanned >= 2000 and exp_bytes > 0:
                    disk_frac = self.bytes_scanned / exp_bytes
                    if disk_frac >= 0.20 and self.files_scanned > base_f * min(0.95, disk_frac) * 1.15:
                        implied = int(self.files_scanned / max(0.20, min(0.96, disk_frac)))
                        implied = min(implied, max(int(base_f * 2.2), self.files_scanned * 2))
                        base_f = max(base_f, int(0.80 * base_f + 0.20 * implied))
                if self.files_scanned >= int(base_f * 0.985) and self.pending_dirs_count > 0:
                    bumped_f = self.files_scanned + max(rem_est_files, int(self.files_scanned * 0.02), 50)
                    base_f = max(base_f, bumped_f)
                elif self.files_scanned > base_f:
                    base_f = self.files_scanned
                self.dynamic_expected_files = max(self.dynamic_expected_files, int(base_f))
                exp_files = self.dynamic_expected_files
            elif self.is_volume_root and exp_bytes > 0:
                floor_f = self.files_scanned + (max(rem_est_files, 50) if self.pending_dirs_count > 0 else 0)
                if self.files_scanned >= 1500 and self.bytes_scanned >= 32 * 1024 * 1024:
                    disk_frac = min(0.97, max(0.03, self.bytes_scanned / exp_bytes))
                    implied_f = int(self.files_scanned / disk_frac)
                    raw_f = max(floor_f, implied_f)
                    self._ema_expected_files = float(raw_f) if self._ema_expected_files <= 0 else (0.25 * raw_f + 0.75 * self._ema_expected_files)
                    exp_files = max(floor_f, int(self._ema_expected_files))
                else:
                    exp_files = floor_f
            else:
                raw_f = self.files_scanned + rem_est_files
                self._ema_expected_files = float(raw_f) if self._ema_expected_files <= 0 else (0.35 * raw_f + 0.65 * self._ema_expected_files)
                exp_files = max(self.files_scanned, int(self._ema_expected_files))

            base_d = max(self.baseline_dirs, self.dynamic_expected_dirs, self.dirs_scanned + self.pending_dirs_count)
            self.dynamic_expected_dirs = max(self.dynamic_expected_dirs, base_d)
            exp_dirs = max(1, self.dynamic_expected_dirs)

            cap = 99.5 if self.pending_dirs_count > 0 else 99.9
            bytes_pct = round(min(cap, (self.bytes_scanned / max(1, exp_bytes)) * 100.0), 1) if exp_bytes > 0 else 0.0
            files_pct = round(min(cap, (self.files_scanned / max(1, exp_files)) * 100.0), 1) if exp_files > 0 else bytes_pct
            dir_pct = round(min(cap, (self.dirs_scanned / max(1, self.dirs_scanned + self.pending_dirs_count)) * 100.0), 1)

            if self.has_baseline:
                walk_pct = round(min(cap, 0.55 * bytes_pct + 0.45 * files_pct), 1)
            elif self.is_volume_root and exp_bytes > 0:
                walk_pct = round(min(cap, 0.65 * bytes_pct + 0.35 * files_pct), 1)
            else:
                walk_pct = round(min(cap, 0.50 * dir_pct + 0.50 * files_pct), 1)
            progress_pct = walk_pct
            fin_pct = 0.0
            base_adjusted = bool(
                (self.baseline_bytes > 0 and exp_bytes > self.baseline_bytes)
                or (self.baseline_files > 0 and exp_files > self.baseline_files)
            )

        vol_pct: float | None = None
        if self.is_volume_root and self.volume_used_bytes > 0:
            vol_pct = round(min(99.9, (self.bytes_scanned / self.volume_used_bytes) * 100.0), 1)

        return {
            "scan_id": self.scan_id,
            "root_path": self.root_path,
            "status": self.status,
            "resource_profile": self.resource_profile,
            "max_depth": self.max_depth,
            "elapsed_seconds": round(total_elapsed, 2),
            "walk_elapsed_seconds": round(walk_elapsed, 2),
            "files_scanned": self.files_scanned,
            "dirs_scanned": self.dirs_scanned,
            "bytes_scanned": self.bytes_scanned,
            "bytes_human": format_bytes(self.bytes_scanned),
            "expected_bytes": int(exp_bytes),
            "expected_bytes_human": format_bytes(exp_bytes) if exp_bytes > 0 else "",
            "expected_files": int(exp_files),
            "expected_dirs": int(exp_dirs),
            "has_baseline": self.has_baseline,
            "base_adjusted": base_adjusted,
            "progress_pct": progress_pct,
            "walk_progress_pct": walk_pct,
            "bytes_progress_pct": bytes_pct,
            "files_progress_pct": files_pct,
            "finalize_phase": self.finalize_phase,
            "finalize_done": self.finalize_done,
            "finalize_total": self.finalize_total,
            "finalize_pct": fin_pct,
            "volume_used_bytes": self.volume_used_bytes,
            "volume_used_human": format_bytes(self.volume_used_bytes) if self.volume_used_bytes > 0 else "",
            "is_volume_root": self.is_volume_root,
            "scanned_pct_of_volume": vol_pct,
            "dirs_progress_pct": dir_pct,
            "files_per_second": round(cur_fps, 1),
            "avg_files_per_second": round(avg_fps, 1),
            "bytes_per_second_human": f"{format_bytes(cur_bps)}/s",
            "avg_bytes_per_second_human": f"{format_bytes(avg_bps)}/s",
            "inaccessible_count": self.inaccessible_count,
            "pending_dirs_count": self.pending_dirs_count,
            "checkpoint_count": self.checkpoint_count,
            "current_path": self.current_path,
            "error": self.error,
            "resumable": self.status in ("paused", "cancelled"),
            "budget": self.budget.to_dict(),
            "memory": mem,
        }


class ScanManager:
    """Orchestrates resource-safe background/synchronous directory scans with crash-safe SQLite pause/resume."""

    def __init__(self, store: ScanStore | None = None, *, cleanup_interrupted: bool = True) -> None:
        self.store = store or ScanStore()
        self._lock = threading.RLock()
        self._active: dict[str, LiveScanState] = {}
        # Any scan left in 'running' state after a close/crash/restart becomes cleanly resumable ('paused')
        if cleanup_interrupted:
            self.store.mark_interrupted_scans_paused(set())

    def _seed_expectations(self, root_str: str, is_vol_root: bool, vol_used: int) -> dict[str, Any]:
        """Seed expected bytes, file count, and folder count from the latest completed scan of this exact path."""
        prev = self.store.get_latest_completed_scan_for_root(root_str)
        if prev and (int(prev.get("total_bytes") or 0) > 0 or int(prev.get("file_count") or 0) > 0):
            prev_bytes = int(prev.get("total_bytes") or 0)
            prev_files = int(prev.get("file_count") or 0)
            prev_dirs = int(prev.get("dir_count") or 0)
            prev_vol_used = int((prev.get("volume_info") or {}).get("used_bytes") or 0)
            if is_vol_root and vol_used > 0 and prev_vol_used > 0:
                vol_delta = vol_used - prev_vol_used
                acc_ratio = max(0.5, min(1.0, prev_bytes / prev_vol_used))
                seed_bytes = max(1, prev_bytes + vol_delta)
                scale = max(0.5, min(2.0, seed_bytes / max(1, prev_bytes)))
                seed_files = max(1, int(prev_files * (0.5 + 0.5 * scale)))
            else:
                acc_ratio = 1.0
                seed_bytes = prev_bytes
                seed_files = prev_files
            return {
                "baseline_bytes": seed_bytes,
                "baseline_files": seed_files,
                "baseline_dirs": prev_dirs,
                "has_baseline": True,
                "accessible_ratio": acc_ratio,
                "dynamic_expected_bytes": seed_bytes,
                "dynamic_expected_files": seed_files,
                "dynamic_expected_dirs": prev_dirs,
            }
        seed_bytes = vol_used if (is_vol_root and vol_used > 0) else 0
        return {
            "baseline_bytes": 0,
            "baseline_files": 0,
            "baseline_dirs": 0,
            "has_baseline": False,
            "accessible_ratio": 1.0,
            "dynamic_expected_bytes": seed_bytes,
            "dynamic_expected_files": 0,
            "dynamic_expected_dirs": 0,
        }

    def start_scan(
        self,
        path: str,
        *,
        resource_profile: str = "balanced",
        max_depth: int = 0,
        include_hidden: bool = True,
        wait: bool = False,
    ) -> dict[str, Any]:
        target = Path(path).expanduser()
        try:
            target = target.resolve()
        except OSError:
            pass
        if not target.exists():
            return {"status": "error", "error": f"Path does not exist: {path}"}
        if not target.is_dir():
            return {"status": "error", "error": f"Path is not a directory: {path}"}

        root_str = _norm_path(str(target))
        root_key = _path_key(root_str)
        # Prevent accidental duplicate concurrent scans (e.g. double-clicking Scan Drive)
        with self._lock:
            for existing in self._active.values():
                if existing.status in ("running", "finalizing"):
                    if _path_key(existing.root_path) == root_key:
                        return existing.to_dict()
                    # Gracefully pause any other running scan so only one scan runs at a time
                    existing.pause_event.set()
                    if callable(existing._notify_budget_cb):
                        existing._notify_budget_cb()
        budget = compute_resource_budget(resource_profile)
        scan_id = f"scan_{int(time.time())}_{uuid.uuid4().hex[:6]}"

        vol_info: dict[str, Any] = {}
        try:
            u = shutil.disk_usage(root_str)
            vol_info = {
                "total_bytes": int(u.total),
                "used_bytes": int(u.used),
                "free_bytes": int(u.free),
                "total_human": format_bytes(u.total),
                "used_human": format_bytes(u.used),
                "free_human": format_bytes(u.free),
                "used_pct": round((u.used / u.total) * 100.0, 1) if u.total else 0.0,
            }
        except OSError:
            pass

        self.store.create_scan_record(
            scan_id=scan_id,
            root_path=root_str,
            resource_profile=budget.profile,
            max_depth=max(0, int(max_depth)),
            volume_info=vol_info,
        )

        is_vol_root = target == target.parent
        vol_used = int(vol_info.get("used_bytes") or 0)
        seeds = self._seed_expectations(root_str, is_vol_root, vol_used)
        state = LiveScanState(
            scan_id=scan_id,
            root_path=root_str,
            resource_profile=budget.profile,
            max_depth=max(0, int(max_depth)),
            budget=budget,
            volume_used_bytes=vol_used,
            is_volume_root=is_vol_root,
            current_path=root_str,
            **seeds,
        )
        with self._lock:
            self._active[scan_id] = state

        worker = threading.Thread(
            target=self._run_scan,
            args=(state, include_hidden, None),
            name=f"roshi-disk-scan-{scan_id}",
            daemon=True,
        )
        worker.start()

        if wait:
            state.done_event.wait()
            rec = self.store.get_scan(scan_id)
            return rec or state.to_dict()

        return state.to_dict()

    def pause_scan(self, scan_id: str) -> dict[str, Any]:
        with self._lock:
            st = self._active.get(scan_id)
            if not st or st.status != "running":
                return {"paused": False, "error": f"No active running scan '{scan_id}'."}
            st.pause_event.set()
            if callable(st._notify_budget_cb):
                st._notify_budget_cb()
            return {"paused": True, "scan_id": scan_id, "status": "pausing"}

    def set_scan_profile(self, scan_id: str, resource_profile: str) -> dict[str, Any]:
        """Change scan speed (`gentle` | `balanced` | `max`) live on the fly or while paused."""
        new_budget = compute_resource_budget(resource_profile)
        with self._lock:
            st = self._active.get(scan_id)
            if st and st.status == "running":
                st.budget = new_budget
                st.resource_profile = new_budget.profile
                apply_low_priority(new_budget)
                if callable(st._notify_budget_cb):
                    st._notify_budget_cb()
                self.store.update_scan_profile(scan_id, new_budget.profile)
                return {
                    "updated": True,
                    "live": True,
                    "scan_id": scan_id,
                    "resource_profile": new_budget.profile,
                    "budget": new_budget.to_dict(),
                }

        rec = self.store.get_scan(scan_id)
        if not rec:
            return {"updated": False, "error": f"Scan not found: {scan_id}"}
        if rec.get("status") == "completed":
            return {"updated": False, "error": f"Scan '{scan_id}' is already completed."}
        self.store.update_scan_profile(scan_id, new_budget.profile)
        return {
            "updated": True,
            "live": False,
            "scan_id": scan_id,
            "status": rec.get("status"),
            "resource_profile": new_budget.profile,
            "budget": new_budget.to_dict(),
        }

    def resume_scan(
        self,
        scan_id: str,
        *,
        resource_profile: str | None = None,
        wait: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            existing = self._active.get(scan_id)
            if existing and existing.status == "running":
                return existing.to_dict()

        rec = self.store.get_scan(scan_id)
        if not rec:
            return {"status": "error", "error": f"Scan not found: {scan_id}"}
        if rec.get("status") == "completed":
            return rec
        cp = self.store.load_scan_checkpoint(scan_id)
        if not cp:
            return {"status": "error", "error": f"Scan '{scan_id}' has no saved checkpoint to resume."}

        eff_profile = resource_profile or str(rec.get("resource_profile") or "balanced")
        budget = compute_resource_budget(eff_profile)
        self.store.update_scan_profile(scan_id, budget.profile)
        vol_info = rec.get("volume_info") or {}
        vol_used = int(vol_info.get("used_bytes") or 0)
        rp = Path(str(rec["root_path"]))
        if vol_used <= 0:
            try:
                vol_used = int(shutil.disk_usage(str(rp)).used)
            except OSError:
                vol_used = 0
        is_vol_root = rp == rp.parent
        seeds = self._seed_expectations(str(rec["root_path"]), is_vol_root, vol_used)
        resumed_bytes = int(cp.get("bytes_scanned") or 0)
        resumed_files = int(cp.get("files_scanned") or 0)
        resumed_dirs = int(cp.get("dirs_scanned") or 0)
        seeds["dynamic_expected_bytes"] = max(int(seeds["dynamic_expected_bytes"]), resumed_bytes)
        seeds["dynamic_expected_files"] = max(int(seeds["dynamic_expected_files"]), resumed_files)
        seeds["dynamic_expected_dirs"] = max(int(seeds["dynamic_expected_dirs"]), resumed_dirs)
        state = LiveScanState(
            scan_id=scan_id,
            root_path=str(rec["root_path"]),
            resource_profile=budget.profile,
            max_depth=int(rec.get("max_depth") or 0),
            budget=budget,
            elapsed_offset=float(cp.get("elapsed_seconds") or 0.0),
            files_scanned=resumed_files,
            dirs_scanned=resumed_dirs,
            bytes_scanned=resumed_bytes,
            inaccessible_count=int(cp.get("inaccessible_count") or 0),
            pending_dirs_count=len(cp.get("pending_dirs") or []),
            volume_used_bytes=vol_used,
            is_volume_root=is_vol_root,
            current_path=str(cp.get("current_path") or rec["root_path"]),
            **seeds,
        )
        with self._lock:
            self._active[scan_id] = state

        worker = threading.Thread(
            target=self._run_scan,
            args=(state, bool(cp.get("include_hidden", True)), cp),
            name=f"roshi-disk-resume-{scan_id}",
            daemon=True,
        )
        worker.start()

        if wait:
            state.done_event.wait()
            updated = self.store.get_scan(scan_id)
            return updated or state.to_dict()

        return state.to_dict()

    def get_live_explore(self, scan_id: str, path: str | None = None, limit: int = 120) -> dict[str, Any] | None:
        """Return live in-memory folder children & growing sizes while a scan is actively running."""
        with self._lock:
            st = self._active.get(scan_id)
            if not st or st.status not in ("running", "finalizing") or not callable(st._live_explore_cb):
                return None
            cb = st._live_explore_cb
        try:
            return cb(path, limit)
        except Exception:
            return None

    def get_status(self, scan_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            active_ids = {sid for sid, s in self._active.items() if s.status in ("running", "finalizing")}
            if scan_id and scan_id in self._active:
                st = self._active[scan_id]
                if st.status in ("running", "finalizing"):
                    return st.to_dict()
            active_list = [s.to_dict() for s in self._active.values() if s.status in ("running", "finalizing")]

        self.store.mark_interrupted_scans_paused(active_ids)

        if scan_id:
            rec = self.store.get_scan(scan_id)
            if rec:
                cp = self.store.load_scan_checkpoint(scan_id)
                if cp:
                    rec["resumable"] = True
                    rec["pending_dirs_count"] = len(cp.get("pending_dirs") or [])
                    rec["files_scanned"] = int(cp.get("files_scanned") or rec.get("file_count") or 0)
                    rec["dirs_scanned"] = int(cp.get("dirs_scanned") or rec.get("dir_count") or 0)
                    rec["bytes_scanned"] = int(cp.get("bytes_scanned") or rec.get("total_bytes") or 0)
                    rec["bytes_human"] = format_bytes(rec["bytes_scanned"])
                    rec["current_path"] = str(cp.get("current_path") or "")
                return rec
            return {"status": "not_found", "scan_id": scan_id}

        return {
            "active_scans": active_list,
            "resumable_scans": self.store.list_resumable_scans(active_scan_ids=active_ids, limit=15),
            "recent_scans": self.store.list_scans(limit=20),
        }

    def cancel_scan(self, scan_id: str) -> dict[str, Any]:
        with self._lock:
            st = self._active.get(scan_id)
            if not st or st.status != "running":
                return {"cancelled": False, "error": f"No active scan '{scan_id}'."}
            st.cancel_event.set()
            if callable(st._notify_budget_cb):
                st._notify_budget_cb()
            return {"cancelled": True, "scan_id": scan_id, "status": "cancelling"}

    def _run_scan(
        self,
        state: LiveScanState,
        include_hidden: bool,
        checkpoint: dict[str, Any] | None = None,
    ) -> None:
        budget = state.budget
        apply_low_priority(budget)

        nodes: dict[int, _NodeBuild] = {}
        children_by_parent: dict[int, list[int]] = {}
        seen_path_keys: dict[str, int] = {}
        dirty_ids: list[int] = []
        cat_totals: dict[str, dict[str, int]] = {}
        pending: deque[tuple[int, str, int]] = deque()
        in_flight: dict[int, tuple[int, str, int]] = {}
        next_id = 1
        root_id = 1
        dir_counter = 0
        last_cp_time = time.monotonic()

        state_lock = threading.Lock()
        work_cond = threading.Condition(state_lock)
        cp_lock = threading.Lock()
        is_nt = os.name == "nt"
        _ext_get = EXT_CATEGORY.get
        _s_isdir = stat.S_ISDIR
        _s_isreg = stat.S_ISREG

        def _live_explore_snapshot(target_path: str | None, limit: int = 120) -> dict[str, Any] | None:
            now_ts = time.time()
            with state_lock:
                if root_id not in nodes:
                    return None
                if target_path:
                    tk = _path_key(target_path)
                    tid = seen_path_keys.get(tk)
                    cur = nodes.get(tid) if tid is not None else nodes.get(root_id)
                else:
                    cur = nodes.get(root_id)
                if cur is None:
                    return None

                ancestors: list[dict[str, Any]] = []
                walk = cur
                guard = 0
                while walk is not None and guard < 64:
                    ancestors.append(
                        {
                            "node_id": walk.node_id,
                            "name": walk.name,
                            "path": walk.path,
                            "size_bytes": walk.size_bytes,
                            "size_human": format_bytes(walk.size_bytes),
                        }
                    )
                    walk = nodes.get(walk.parent_id) if walk.parent_id is not None else None
                    guard += 1
                ancestors.reverse()

                cids = children_by_parent.get(cur.node_id, [])
                child_nodes = [nodes[cid] for cid in cids if cid in nodes]
                child_nodes.sort(key=lambda n: (n.size_bytes, n.file_count), reverse=True)
                child_nodes = child_nodes[: max(1, min(300, int(limit)))]

                # Collect active/queued path prefixes (tiny under DFS!) so UI knows which folders finished scanning
                sep = "\\" if is_nt else "/"
                active_keys = [
                    (p.lower() if is_nt else p)
                    for (_, p, _) in list(in_flight.values()) + list(pending)[:400]
                ]

                parent_size = max(1, cur.size_bytes)
                max_child_size = max((n.size_bytes for n in child_nodes), default=1) or 1
                children_out: list[dict[str, Any]] = []
                for n in child_nodes:
                    pct = round((n.size_bytes / parent_size) * 100.0, 2) if cur.size_bytes > 0 else 0.0
                    age_days = max(0, int((now_ts - n.mtime) / 86400.0)) if n.mtime > 0 else 0
                    is_scanning = False
                    if n.is_dir and active_keys:
                        pk_prefix = n.path_key if n.path_key.endswith(sep) else (n.path_key + sep)
                        is_scanning = any(ak == n.path_key or ak.startswith(pk_prefix) for ak in active_keys)
                    children_out.append(
                        {
                            "node_id": n.node_id,
                            "parent_id": n.parent_id,
                            "name": n.name,
                            "path": n.path,
                            "is_dir": n.is_dir,
                            "size_bytes": n.size_bytes,
                            "size_human": format_bytes(n.size_bytes),
                            "file_count": n.file_count,
                            "dir_count": n.dir_count,
                            "category": n.category,
                            "ext": n.ext,
                            "depth": n.depth,
                            "age_days": age_days,
                            "pct_of_parent": pct,
                            "gravity_pull": round(n.size_bytes / max_child_size, 4),
                            "scanning": is_scanning,
                        }
                    )

                tot_cat_bytes = max(1, sum(v["size_bytes"] for v in cat_totals.values()))
                cats_out = [
                    {
                        "category": k,
                        "size_bytes": v["size_bytes"],
                        "size_human": format_bytes(v["size_bytes"]),
                        "file_count": v["file_count"],
                        "pct": round((v["size_bytes"] / tot_cat_bytes) * 100.0, 1),
                    }
                    for k, v in sorted(cat_totals.items(), key=lambda kv: kv[1]["size_bytes"], reverse=True)
                ]

                return {
                    "scan_id": state.scan_id,
                    "live": True,
                    "status": state.status,
                    "current": {
                        "node_id": cur.node_id,
                        "name": cur.name,
                        "path": cur.path,
                        "is_dir": cur.is_dir,
                        "size_bytes": cur.size_bytes,
                        "size_human": format_bytes(cur.size_bytes),
                        "file_count": cur.file_count,
                        "dir_count": cur.dir_count,
                        "category": cur.category,
                    },
                    "ancestors": ancestors,
                    "children": children_out,
                    "categories": cats_out,
                }

        state._live_explore_cb = _live_explore_snapshot

        def _row_tuple(n: _NodeBuild) -> tuple[Any, ...]:
            return (
                state.scan_id,
                n.node_id,
                n.parent_id,
                n.path,
                n.path_key,
                n.name,
                1 if n.is_dir else 0,
                n.size_bytes,
                n.own_bytes,
                n.file_count,
                n.dir_count,
                n.ext,
                n.category,
                n.mtime,
                n.depth,
            )

        def _flush_checkpoint(status_label: str, error_msg: str = "", force: bool = False) -> None:
            nonlocal last_cp_time
            if not force:
                # Non-blocking acquire so at most one thread checkpoints while others keep scanning!
                if not cp_lock.acquire(blocking=False):
                    return
            else:
                cp_lock.acquire()
            try:
                with state_lock:
                    if not force and len(dirty_ids) < 25000 and (time.monotonic() - last_cp_time) < 6.0:
                        return
                    batch_nodes = [nodes[nid] for nid in dirty_ids if nid in nodes]
                    dirty_ids.clear()
                    snap_in_flight = list(in_flight.values())
                    snap_pending_raw = list(pending)
                    snap_next = next_id
                    snap_files = state.files_scanned
                    snap_dirs = state.dirs_scanned
                    snap_bytes = state.bytes_scanned
                    snap_inacc = state.inaccessible_count
                    snap_cur = state.current_path
                    snap_cats = {k: dict(v) for k, v in cat_totals.items()}
                    snap_elapsed = state.elapsed_offset + (time.monotonic() - state.started_at)
                    state.pending_dirs_count = len(snap_in_flight) + len(snap_pending_raw)
                    last_cp_time = time.monotonic()

                # Build tuples + serialize + write SQLite completely OUTSIDE state_lock so workers never stall!
                batch_rows = [_row_tuple(n) for n in batch_nodes]
                snap_pending = [[a, b, c] for (a, b, c) in snap_in_flight]
                snap_pending.extend([a, b, c] for (a, b, c) in snap_pending_raw)

                self.store.save_scan_checkpoint(
                    scan_id=state.scan_id,
                    batch_rows=batch_rows,
                    status=status_label,
                    next_node_id=snap_next,
                    include_hidden=include_hidden,
                    files_scanned=snap_files,
                    dirs_scanned=snap_dirs,
                    bytes_scanned=snap_bytes,
                    inaccessible_count=snap_inacc,
                    elapsed_seconds=snap_elapsed,
                    current_path=snap_cur,
                    cat_totals=snap_cats,
                    pending_dirs=snap_pending,
                    error=error_msg,
                )
                state.checkpoint_count += 1
            finally:
                cp_lock.release()

        try:
            if checkpoint is not None:
                # Hydrate existing nodes + pending queue from SQLite checkpoint
                persisted = self.store.load_scan_nodes(state.scan_id)
                for r in persisted:
                    nb = _NodeBuild(
                        node_id=int(r["node_id"]),
                        parent_id=int(r["parent_id"]) if r["parent_id"] is not None else None,
                        path=str(r["path"]),
                        path_key=str(r["path_key"]),
                        name=str(r["name"]),
                        is_dir=bool(r["is_dir"]),
                        size_bytes=int(r["size_bytes"] or 0),
                        own_bytes=int(r["own_bytes"] or 0),
                        file_count=int(r["file_count"] or 0),
                        dir_count=int(r["dir_count"] or 0),
                        ext=str(r["ext"] or ""),
                        category=str(r["category"] or "other"),
                        mtime=float(r["mtime"] or 0.0),
                        depth=int(r["depth"] or 0),
                    )
                    nodes[nb.node_id] = nb
                    seen_path_keys[nb.path_key] = nb.node_id
                    if nb.parent_id is not None:
                        children_by_parent.setdefault(nb.parent_id, []).append(nb.node_id)
                    else:
                        root_id = nb.node_id
                # Recompute live ancestor totals on resumed checkpoint nodes so planets show accurate growing sizes immediately
                for n in nodes.values():
                    if n.is_dir:
                        n.size_bytes = n.own_bytes
                        n.file_count = 0
                        n.dir_count = 0
                for n in sorted(nodes.values(), key=lambda x: x.depth, reverse=True):
                    if n.parent_id is not None and n.parent_id in nodes:
                        p = nodes[n.parent_id]
                        p.size_bytes += n.size_bytes
                        if n.is_dir:
                            p.file_count += n.file_count
                            p.dir_count += n.dir_count + 1
                        else:
                            p.file_count += 1
                next_id = max(int(checkpoint.get("next_node_id") or 1), (max(nodes.keys()) + 1) if nodes else 1)
                for k, v in (checkpoint.get("cat_totals") or {}).items():
                    if isinstance(v, dict):
                        cat_totals[str(k)] = {
                            "size_bytes": int(v.get("size_bytes") or 0),
                            "file_count": int(v.get("file_count") or 0),
                        }
                for item in (checkpoint.get("pending_dirs") or []):
                    if isinstance(item, (list, tuple)) and len(item) == 3:
                        pending.append((int(item[0]), str(item[1]), int(item[2])))
                state.pending_dirs_count = len(pending)
                if root_id not in nodes:
                    root_name = Path(state.root_path).name or state.root_path
                    nodes[1] = _NodeBuild(
                        node_id=1,
                        parent_id=None,
                        path=state.root_path,
                        path_key=_path_key(state.root_path),
                        name=root_name,
                        is_dir=True,
                        depth=0,
                    )
                    seen_path_keys[nodes[1].path_key] = 1
                    root_id = 1
                    next_id = max(next_id, 2)
                # Mark status back to running in DB
                _flush_checkpoint("running", "", force=True)
            else:
                root_name = Path(state.root_path).name or state.root_path
                try:
                    root_mtime = os.stat(state.root_path).st_mtime
                except OSError:
                    root_mtime = 0.0
                root_id = 1
                next_id = 2
                root_node = _NodeBuild(
                    node_id=root_id,
                    parent_id=None,
                    path=state.root_path,
                    path_key=_path_key(state.root_path),
                    name=root_name,
                    is_dir=True,
                    mtime=root_mtime,
                    depth=0,
                )
                nodes[root_id] = root_node
                seen_path_keys[root_node.path_key] = root_id
                dirty_ids.append(root_id)
                pending.append((root_id, state.root_path, 0))
                state.pending_dirs_count = 1
                _flush_checkpoint("running", "", force=True)

            stop_event = threading.Event()

            def _notify_workers() -> None:
                with work_cond:
                    work_cond.notify_all()

            state._notify_budget_cb = _notify_workers

            def _should_stop() -> bool:
                return state.pause_event.is_set() or state.cancel_event.is_set() or stop_event.is_set()

            def _worker_loop(worker_idx: int) -> None:
                nonlocal next_id, dir_counter
                while True:
                    with work_cond:
                        while not _should_stop():
                            cur_max_workers = max(1, int(state.budget.worker_threads))
                            if not pending and not in_flight:
                                work_cond.notify_all()
                                return
                            if worker_idx < cur_max_workers and pending:
                                break
                            work_cond.wait(timeout=0.12)
                        if _should_stop() or (not pending and not in_flight):
                            work_cond.notify_all()
                            return
                        # Depth-First pop() keeps pending queue compact (~hundreds instead of ~200k dirs!)
                        cur_id, cur_path, cur_depth = pending.pop()
                        in_flight[cur_id] = (cur_id, cur_path, cur_depth)
                        state.pending_dirs_count = len(pending) + len(in_flight)
                        state.current_path = cur_path
                        dir_counter += 1
                        my_dir_num = dir_counter

                    cur_budget = state.budget
                    if my_dir_num % max(1, cur_budget.yield_every_dirs) == 0:
                        if cur_budget.yield_sleep_s > 0:
                            time.sleep(cur_budget.yield_sleep_s)
                        if my_dir_num % max(1, cur_budget.yield_every_dirs * 8) == 0:
                            wait_for_ram_headroom(cur_budget, max_wait_s=4.0)

                    discovered_entries: list[tuple[bool, str, str, int, float, str, str, int, int, int]] = []
                    local_inacc = 0
                    aborted_mid_dir = False

                    try:
                        with os.scandir(cur_path) as it:
                            for entry in it:
                                if _should_stop():
                                    aborted_mid_dir = True
                                    break
                                name = entry.name
                                if not include_hidden and name.startswith("."):
                                    continue
                                try:
                                    st = entry.stat(follow_symlinks=False)
                                except (PermissionError, OSError):
                                    local_inacc += 1
                                    continue
                                if is_nt:
                                    if getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
                                        continue
                                elif _is_reparse_or_symlink(entry, st):
                                    continue

                                mode = st.st_mode
                                entry_path = entry.path
                                if _s_isdir(mode):
                                    if state.max_depth == 0 or (cur_depth + 1) <= state.max_depth:
                                        discovered_entries.append((True, entry_path, name, 0, float(st.st_mtime), "", "other", 0, 0, 1))
                                    else:
                                        sub_b, sub_f, sub_d, sub_i = self._fast_rollup_dir(entry_path, state.cancel_event)
                                        local_inacc += sub_i
                                        discovered_entries.append((True, entry_path, name, sub_b, float(st.st_mtime), "", "other", sub_f, sub_d, 0))
                                elif _s_isreg(mode):
                                    sz = int(st.st_size)
                                    dot = name.rfind(".")
                                    ext_low = name[dot:].lower() if dot > 0 else ""
                                    cat = _ext_get(ext_low, "other")
                                    discovered_entries.append((False, entry_path, name, sz, float(st.st_mtime), ext_low, cat, 1, 0, 0))
                    except (PermissionError, OSError):
                        local_inacc += 1

                    need_cp = False
                    with work_cond:
                        in_flight.pop(cur_id, None)
                        if aborted_mid_dir:
                            # Put back on top of stack so resume scans this directory cleanly
                            pending.append((cur_id, cur_path, cur_depth))
                        else:
                            state.inaccessible_count += local_inacc
                            dir_delta_bytes = 0
                            dir_delta_files = 0
                            dir_delta_dirs = 0
                            dir_top_cat = ""
                            dir_top_cat_bytes = 0
                            cur_child_list = children_by_parent.setdefault(cur_id, [])
                            for is_dir, ep, ename, esz, emtime, eext, ecat, efcount, edcount, recurse_flag in discovered_entries:
                                pk = ep.lower() if is_nt else ep
                                if pk in seen_path_keys:
                                    continue
                                cid = next_id
                                next_id += 1
                                nb = _NodeBuild(
                                    node_id=cid,
                                    parent_id=cur_id,
                                    path=ep,
                                    path_key=pk,
                                    name=ename,
                                    is_dir=is_dir,
                                    size_bytes=esz if not is_dir or not recurse_flag else 0,
                                    own_bytes=esz if not is_dir or not recurse_flag else 0,
                                    file_count=efcount,
                                    dir_count=edcount,
                                    ext=eext,
                                    category=ecat,
                                    mtime=emtime,
                                    depth=cur_depth + 1,
                                )
                                nodes[cid] = nb
                                seen_path_keys[pk] = cid
                                cur_child_list.append(cid)
                                dirty_ids.append(cid)
                                if is_dir:
                                    state.dirs_scanned += 1
                                    dir_delta_dirs += 1
                                    if recurse_flag:
                                        pending.append((cid, ep, cur_depth + 1))
                                    else:
                                        state.bytes_scanned += esz
                                        state.files_scanned += efcount
                                        state.dirs_scanned += edcount
                                        dir_delta_bytes += esz
                                        dir_delta_files += efcount
                                        dir_delta_dirs += edcount
                                else:
                                    state.files_scanned += 1
                                    state.bytes_scanned += esz
                                    dir_delta_bytes += esz
                                    dir_delta_files += 1
                                    if esz > dir_top_cat_bytes:
                                        dir_top_cat_bytes = esz
                                        dir_top_cat = ecat
                                    cur_c = cat_totals.get(ecat)
                                    if cur_c is None:
                                        cat_totals[ecat] = {"size_bytes": esz, "file_count": 1}
                                    else:
                                        cur_c["size_bytes"] += esz
                                        cur_c["file_count"] += 1

                            # Live O(depth) ancestor rollup once per directory so 3D planets grow smoothly in real time!
                            if dir_delta_bytes or dir_delta_files or dir_delta_dirs:
                                walk_id: int | None = cur_id
                                hops = 0
                                while walk_id is not None and hops < 64:
                                    anc = nodes.get(walk_id)
                                    if anc is None:
                                        break
                                    anc.size_bytes += dir_delta_bytes
                                    anc.file_count += dir_delta_files
                                    anc.dir_count += dir_delta_dirs
                                    if dir_top_cat and anc.category == "other":
                                        anc.category = dir_top_cat
                                    walk_id = anc.parent_id
                                    hops += 1

                        state.pending_dirs_count = len(pending) + len(in_flight)
                        need_cp = (len(dirty_ids) >= 25000) or ((time.monotonic() - last_cp_time) >= 6.0)
                        work_cond.notify_all()

                    if need_cp and not _should_stop():
                        _flush_checkpoint("running", "", force=False)

            max_slots = max(compute_resource_budget("max").worker_threads, int(state.budget.worker_threads), 1)
            if max_slots > 1:
                with ThreadPoolExecutor(max_workers=max_slots, thread_name_prefix="roshi-disk") as pool:
                    futs = [pool.submit(_worker_loop, idx) for idx in range(max_slots)]
                    for fut in futs:
                        fut.result()
            else:
                _worker_loop(0)

            if state.pause_event.is_set():
                state.status = "paused"
                _flush_checkpoint("paused", "Paused by user — ready to resume.", force=True)
                return

            if state.cancel_event.is_set():
                state.status = "cancelled"
                _flush_checkpoint("cancelled", "Cancelled by user (checkpoint kept — resume or discard).", force=True)
                return

            state.freeze_walk_metrics()
            state.status = "finalizing"
            state.finalize_phase = "rollup"
            state.finalize_done = 0
            state.finalize_total = max(1, len(nodes))
            state.current_path = "Computing exact folder rollups & dominant file categories..."

            # Wait for any background non-blocking checkpoint to finish before finalizing
            with cp_lock:
                pass

            # Reset rolled-up directory totals before exact bottom-up pass
            for n in nodes.values():
                if n.is_dir:
                    n.size_bytes = n.own_bytes
                    n.file_count = 0
                    n.dir_count = 0

            # Bottom-up size & count rollup (by depth descending)
            by_depth = sorted(nodes.values(), key=lambda n: n.depth, reverse=True)
            for n in by_depth:
                if n.parent_id is not None and n.parent_id in nodes:
                    p = nodes[n.parent_id]
                    p.size_bytes += n.size_bytes
                    if n.is_dir:
                        p.file_count += n.file_count
                        p.dir_count += n.dir_count + 1
                    else:
                        p.file_count += 1

            # Determine dominant category for each directory (fast visual tinting in Gravity Well)
            dir_cat_bytes: dict[int, dict[str, int]] = {}
            for n in by_depth:
                if n.parent_id is None:
                    continue
                if not n.is_dir:
                    dmap = dir_cat_bytes.setdefault(n.parent_id, {})
                    dmap[n.category] = dmap.get(n.category, 0) + n.size_bytes
                else:
                    own_map = dir_cat_bytes.get(n.node_id)
                    if own_map:
                        dom_cat = max(own_map.items(), key=lambda kv: kv[1])[0]
                        n.category = dom_cat
                        pmap = dir_cat_bytes.setdefault(n.parent_id, {})
                        for ck, cv in own_map.items():
                            pmap[ck] = pmap.get(ck, 0) + cv
            root_map = dir_cat_bytes.get(root_id)
            if root_map:
                nodes[root_id].category = max(root_map.items(), key=lambda kv: kv[1])[0]

            with state_lock:
                remaining_rows = [_row_tuple(nodes[nid]) for nid in dirty_ids if nid in nodes]
                dirty_ids.clear()
            dir_updates = [
                (n.size_bytes, n.file_count, n.dir_count, n.category, state.scan_id, n.node_id)
                for n in nodes.values()
                if n.is_dir
            ]

            cat_summary = {
                k: {
                    "size_bytes": v["size_bytes"],
                    "size_human": format_bytes(v["size_bytes"]),
                    "file_count": v["file_count"],
                    "label": CATEGORY_META.get(k, {}).get("label", k),
                    "color": CATEGORY_META.get(k, {}).get("color", "#94a3b8"),
                }
                for k, v in sorted(cat_totals.items(), key=lambda kv: kv[1]["size_bytes"], reverse=True)
            }

            def _on_finalize_progress(phase: str, done: int, total: int) -> None:
                state.finalize_phase = phase
                state.finalize_done = done
                state.finalize_total = max(1, total)
                if phase == "flush_nodes":
                    state.current_path = f"Writing final discovered nodes ({done:,} / {total:,})..."
                elif phase == "save_dirs":
                    state.current_path = f"Committing folder rollups to SQLite ({done:,} / {total:,} folders)..."
                elif phase == "done":
                    state.current_path = "Snapshot saved!"

            root_node = nodes[root_id]
            total_elapsed = state.elapsed_offset + (time.monotonic() - state.started_at)
            self.store.finalize_scan_incremental(
                scan_id=state.scan_id,
                remaining_rows=remaining_rows,
                dir_updates=dir_updates,
                elapsed_seconds=total_elapsed,
                total_bytes=root_node.size_bytes,
                file_count=root_node.file_count,
                dir_count=root_node.dir_count,
                inaccessible_count=state.inaccessible_count,
                category_summary=cat_summary,
                progress_cb=_on_finalize_progress,
            )
            state.bytes_scanned = root_node.size_bytes
            state.pending_dirs_count = 0
            state.status = "completed"
        except Exception as exc:
            state.status = "error"
            state.error = str(exc)
            self.store.mark_scan_failed(
                state.scan_id,
                "error",
                str(exc),
                state.elapsed_offset + (time.monotonic() - state.started_at),
            )
        finally:
            # Release heavy in-memory node graph closures immediately so idle RAM drops back to ~40 MB
            state._live_explore_cb = None
            state._notify_budget_cb = None
            state.done_event.set()
            with self._lock:
                if self._active.get(state.scan_id) is state:
                    del self._active[state.scan_id]
            nodes.clear()
            children_by_parent.clear()
            seen_path_keys.clear()
            dirty_ids.clear()
            gc.collect()

    @staticmethod
    def _fast_rollup_dir(root_path: str, cancel_event: threading.Event) -> tuple[int, int, int, int]:
        total_b = total_f = total_d = total_i = 0
        stack = [root_path]
        while stack and not cancel_event.is_set():
            p = stack.pop()
            try:
                with os.scandir(p) as it:
                    for entry in it:
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            total_i += 1
                            continue
                        if _is_reparse_or_symlink(entry, st):
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            total_d += 1
                            stack.append(entry.path)
                        elif stat.S_ISREG(st.st_mode):
                            total_f += 1
                            total_b += int(st.st_size)
            except OSError:
                total_i += 1
        return total_b, total_f, total_d, total_i


def _partial_hash(path: str, size_bytes: int, chunk: int = 16384) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read(chunk))
            if size_bytes > chunk * 2:
                fh.seek(max(0, size_bytes - chunk))
                h.update(fh.read(chunk))
        return h.hexdigest()
    except OSError:
        return None


def _full_sha256(path: str, chunk: int = 262144) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                buf = fh.read(chunk)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest()
    except OSError:
        return None


def find_duplicate_files(
    store: ScanStore,
    scan_id: str,
    path: str | None = None,
    *,
    min_size_mb: float = 1.0,
    max_groups: int = 50,
    max_seconds: float = 12.0,
    match_mode: str = "size_ext",
    verify_sha256: bool = False,
) -> dict[str, Any]:
    """Find duplicate files from the cached SQLite snapshot metadata (zero disk I/O by default).

    By default (`verify_sha256=False`), matches files purely from indexed snapshot metadata
    (`name_size`, `size_ext`, or `size_only`) in milliseconds without touching the drive.
    Pass `verify_sha256=True` only when explicit byte-for-byte disk verification is requested.
    """
    min_bytes = max(4096, int(float(min_size_mb) * 1024 * 1024))
    if not verify_sha256:
        meta = store.get_metadata_duplicate_groups(
            scan_id,
            path,
            min_size_bytes=min_bytes,
            match_mode=match_mode,
            max_groups=max_groups,
        )
        groups = meta["groups"]
        total_wasted = sum(int(g["wasted_bytes"]) for g in groups)
        return {
            "scan_id": scan_id,
            "method": "snapshot_metadata",
            "match_mode": meta["match_mode"],
            "verified_sha256": False,
            "disk_reads": 0,
            "min_size_mb": float(min_size_mb),
            "group_count": len(groups),
            "total_groups_found": int(meta.get("total_groups_found", len(groups))),
            "total_wasted_bytes": total_wasted,
            "total_wasted_human": format_bytes(total_wasted),
            "files_checked": int(meta.get("files_checked", 0)),
            "truncated_by_budget": int(meta.get("total_groups_found", len(groups))) > len(groups),
            "groups": groups,
        }

    candidates = store.get_duplicate_size_candidates(
        scan_id,
        path,
        min_size_bytes=min_bytes,
        max_size_groups=max(20, int(max_groups) * 4),
    )

    deadline = time.monotonic() + max(2.0, float(max_seconds))
    dup_groups: list[dict[str, Any]] = []
    files_hashed = 0
    truncated = False

    for sz, paths in candidates:
        if time.monotonic() > deadline or len(dup_groups) >= max_groups:
            truncated = True
            break
        partial_buckets: dict[str, list[str]] = {}
        for p in paths:
            if not os.path.isfile(p):
                continue
            ph = _partial_hash(p, sz)
            if ph:
                partial_buckets.setdefault(ph, []).append(p)
                files_hashed += 1

        for _, p_list in partial_buckets.items():
            if len(p_list) < 2:
                continue
            if time.monotonic() > deadline:
                truncated = True
                break
            full_buckets: dict[str, list[str]] = {}
            for p in p_list:
                fh = _full_sha256(p)
                if fh:
                    full_buckets.setdefault(fh, []).append(p)
            for sha, exact_list in full_buckets.items():
                if len(exact_list) >= 2:
                    wasted = sz * (len(exact_list) - 1)
                    dup_groups.append(
                        {
                            "sha256": sha[:16],
                            "name": Path(exact_list[0]).name,
                            "size_bytes": sz,
                            "size_human": format_bytes(sz),
                            "count": len(exact_list),
                            "wasted_bytes": wasted,
                            "wasted_human": format_bytes(wasted),
                            "confidence": "verified",
                            "match_label": "Verified SHA-256",
                            "verified_sha256": True,
                            "files": exact_list,
                        }
                    )

    dup_groups.sort(key=lambda g: g["wasted_bytes"], reverse=True)
    total_wasted = sum(g["wasted_bytes"] for g in dup_groups)
    return {
        "scan_id": scan_id,
        "method": "sha256_disk_verified",
        "match_mode": "sha256",
        "verified_sha256": True,
        "disk_reads": files_hashed,
        "min_size_mb": float(min_size_mb),
        "group_count": len(dup_groups),
        "total_groups_found": len(dup_groups),
        "total_wasted_bytes": total_wasted,
        "total_wasted_human": format_bytes(total_wasted),
        "files_checked": files_hashed,
        "truncated_by_budget": truncated,
        "groups": dup_groups[:max_groups],
    }
