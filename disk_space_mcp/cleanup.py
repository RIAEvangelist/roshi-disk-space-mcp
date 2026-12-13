"""Safe, reversible cleanup engine (OS Recycle Bin / Trash), system path guardrails & OS file reveal.

Zero third-party dependencies:
  - Windows: Win32 `shell32.SHFileOperationW` with `FO_DELETE | FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT`
  - macOS: Moves into `~/.Trash` (with collision suffix)
  - Linux: FreeDesktop Trash (`~/.local/share/Trash/files` + `.trashinfo`)
  - Hard-blocks OS roots, system folders, and top-level Roshi data vaults from accidental deletion.
  - Every cleanup action is recorded in `~/.roshi-disk-space-mcp/cleanup_audit.jsonl`.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from .store import ScanStore, _norm_path, _path_key, default_state_dir, format_bytes

_ROSHI_VAULT_NAMES = {
    "roshirecordings",
    "roshigooglechat",
    "roshigooglemessages",
    "roshiservers",
    "roshimodels",
    "roshispeech",
    "roshitranscripts",
    "roshionelegal",
    "roshiagentboard",
    "signalexports",
}


def _protected_paths() -> list[Path]:
    home = Path.home().resolve()
    protected: list[Path] = [home]
    if sys.platform == "win32":
        sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
        win_dir = os.environ.get("SystemRoot", r"C:\Windows")
        for p in (
            sys_drive,
            win_dir,
            os.path.join(sys_drive, "Program Files"),
            os.path.join(sys_drive, "Program Files (x86)"),
            os.path.join(sys_drive, "ProgramData"),
            os.path.join(sys_drive, "Users"),
            os.path.join(sys_drive, "System Volume Information"),
            str(home / "Desktop"),
            str(home / "Documents"),
            str(home / "AppData"),
            str(home / "AppData" / "Roaming"),
            str(home / "AppData" / "Local"),
        ):
            try:
                protected.append(Path(p).resolve())
            except OSError:
                pass
        # Protect drive roots A:\ .. Z:\
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            root = Path(f"{ch}:\\")
            if root.exists():
                protected.append(root)
    else:
        for p in ("/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt", "/proc", "/root", "/sbin", "/sys", "/System", "/usr", "/var", "/Applications", "/Library", "/Users"):
            try:
                protected.append(Path(p).resolve())
            except OSError:
                pass
    return protected


def check_path_safety(target: Path) -> tuple[bool, str]:
    """Return (is_allowed, reason). Blocks OS/user roots and top-level Roshi vaults."""
    try:
        resolved = target.expanduser().resolve()
    except OSError as exc:
        return (False, f"Cannot resolve path: {exc}")

    # Drive root / filesystem root check
    if resolved == resolved.parent:
        return (False, "Blocked: cannot delete a filesystem or drive root.")

    res_low = str(resolved).lower() if os.name == "nt" else str(resolved)
    for prot in _protected_paths():
        prot_low = str(prot).lower() if os.name == "nt" else str(prot)
        if res_low == prot_low:
            return (False, f"Blocked: '{resolved}' is a protected system/user root directory.")

    # Protect top-level Roshi vaults & private ~/.roshi-*-mcp dirs
    home = Path.home().resolve()
    try:
        rel = resolved.relative_to(home)
        parts = rel.parts
        if len(parts) == 1:
            top = parts[0].lower()
            if top in _ROSHI_VAULT_NAMES or (top.startswith(".roshi-") and top.endswith("-mcp")):
                return (
                    False,
                    f"Blocked: '{resolved}' is a protected Roshi user vault or private state directory.",
                )
    except ValueError:
        pass

    return (True, "ok")


def _measure_path_quick(target: Path, max_entries: int = 25000) -> tuple[int, int, bool]:
    """Quickly compute (bytes, item_count, capped) for preview reporting."""
    try:
        if target.is_symlink() or target.is_file():
            return (int(target.lstat().st_size), 1, False)
    except OSError:
        return (0, 0, False)

    total_b = 0
    total_items = 0
    stack = [str(target)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    total_items += 1
                    if total_items > max_entries:
                        return (total_b, total_items, True)
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if entry.is_dir(follow_symlinks=False) and not entry.is_symlink():
                            stack.append(entry.path)
                        else:
                            total_b += int(st.st_size)
                    except OSError:
                        pass
        except OSError:
            pass
    return (total_b, max(1, total_items), False)


def move_to_trash(target: Path) -> tuple[bool, str]:
    """Reversibly send a file or directory to the OS Recycle Bin / Trash using stdlib only."""
    path_str = str(target.resolve())

    if sys.platform == "win32":
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", wintypes.WORD),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 0x0003
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400

        op = SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        # Double-null terminated wide string required by SHFileOperationW
        op.pFrom = path_str + "\0\0"
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc == 0 and not op.fAnyOperationsAborted:
            return (True, "Moved to Windows Recycle Bin")
        return (False, f"Windows Recycle Bin failed (code={rc}, aborted={bool(op.fAnyOperationsAborted)})")

    if sys.platform == "darwin":
        trash_dir = Path.home() / ".Trash"
        trash_dir.mkdir(parents=True, exist_ok=True)
        dest = trash_dir / target.name
        idx = 1
        while dest.exists():
            dest = trash_dir / f"{target.stem}_{idx}{target.suffix}"
            idx += 1
        try:
            shutil.move(path_str, str(dest))
            return (True, f"Moved to Trash ({dest})")
        except OSError as exc:
            return (False, str(exc))

    # Linux / FreeDesktop Trash specification
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    files_dir = xdg_data / "Trash" / "files"
    info_dir = xdg_data / "Trash" / "info"
    files_dir.mkdir(parents=True, exist_ok=True)
    info_dir.mkdir(parents=True, exist_ok=True)
    dest_name = target.name
    dest = files_dir / dest_name
    idx = 1
    while dest.exists():
        dest_name = f"{target.stem}_{idx}{target.suffix}"
        dest = files_dir / dest_name
        idx += 1
    try:
        now_s = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        info_content = (
            "[Trash Info]\n"
            f"Path={urllib.parse.quote(path_str)}\n"
            f"DeletionDate={now_s}\n"
        )
        (info_dir / f"{dest_name}.trashinfo").write_text(info_content, encoding="utf-8")
        shutil.move(path_str, str(dest))
        return (True, f"Moved to Trash ({dest})")
    except OSError as exc:
        return (False, str(exc))


def _win_long_path(path_str: str) -> str:
    """Prefix Windows paths with \\\\?\\ when long so nested caches/repos never hit MAX_PATH."""
    if sys.platform != "win32":
        return path_str
    if path_str.startswith("\\\\?\\"):
        return path_str
    if len(path_str) < 240:
        return path_str
    if path_str.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path_str.lstrip("\\")
    return "\\\\?\\" + path_str


def _clear_readonly(path_str: str) -> None:
    """Clear READONLY/HIDDEN/SYSTEM attributes (e.g. Git object files) so deletion succeeds cleanly."""
    try:
        if sys.platform == "win32":
            # FILE_ATTRIBUTE_NORMAL = 0x80
            ctypes.windll.kernel32.SetFileAttributesW(path_str, 0x80)
    except Exception:
        pass
    try:
        os.chmod(path_str, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _permanent_delete(target: Path) -> tuple[bool, str]:
    raw_path = str(target.resolve())
    root_path = _win_long_path(raw_path)

    # Single file or symlink/junction
    try:
        if target.is_symlink() or target.is_file():
            try:
                os.unlink(root_path)
            except PermissionError:
                _clear_readonly(root_path)
                os.unlink(root_path)
            return (True, "Permanently deleted")
    except OSError as exc:
        return (False, str(exc))

    # Directory tree: clear read-only flags (e.g. Git objects) on the fly & collect any truly locked files
    locked_errors: list[str] = []

    def _on_exc(func: Any, p: str, exc: BaseException) -> None:
        lp = _win_long_path(p)
        _clear_readonly(lp)
        try:
            parent_dir = os.path.dirname(lp)
            if parent_dir:
                _clear_readonly(parent_dir)
        except Exception:
            pass
        try:
            func(lp)
            return
        except OSError as retry_exc:
            if len(locked_errors) < 5:
                locked_errors.append(f"{retry_exc}")

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(root_path, onexc=_on_exc)
        else:
            def _on_err(func: Any, p: str, exc_info: Any) -> None:
                _on_exc(func, p, exc_info[1] if exc_info else OSError("delete failed"))

            shutil.rmtree(root_path, onerror=_on_err)
    except OSError as exc:
        locked_errors.append(str(exc))

    if not target.exists():
        return (True, "Permanently deleted")

    if locked_errors:
        sample = "; ".join(locked_errors[:2])
        more = f" (+{len(locked_errors) - 2} more)" if len(locked_errors) > 2 else ""
        return (False, f"Could not remove locked/protected items: {sample}{more}")
    return (False, f"Directory still exists after deletion attempt: {raw_path}")


def compute_post_cleanup_rescan_roots(
    removed_paths: list[str],
    partial_paths: list[str] | None = None,
) -> list[str]:
    """Return the highest independent existing directories with no deleted parent dir.

    Rules:
      1. For each deleted path, walk up to its nearest existing directory that is neither
         deleted itself nor inside any deleted ancestor directory.
      2. For any partially-cleaned directory that still exists, start at that directory
         itself (unless it has a deleted ancestor, in which case walk up above it).
      3. Collapse nested directories so if directory A is an ancestor of directory B,
         only A is kept — leaving only the highest independent roots to rescan.
    """
    deleted_keys: set[str] = set()
    for rp in removed_paths:
        s = str(rp or "").strip()
        if s:
            deleted_keys.add(_path_key(s))

    sep = "\\" if os.name == "nt" else "/"

    def _is_same_or_inside(child_key: str, ancestor_key: str) -> bool:
        if child_key == ancestor_key:
            return True
        prefix = ancestor_key if ancestor_key.endswith(sep) else (ancestor_key + sep)
        return child_key.startswith(prefix)

    def _has_deleted_self_or_ancestor(path_obj: Path) -> bool:
        pk = _path_key(str(path_obj))
        for dk in deleted_keys:
            if _is_same_or_inside(pk, dk):
                return True
        return False

    candidates: dict[str, Path] = {}

    def _add_nearest_surviving(start_dir: Path) -> None:
        cur = start_dir
        guard = 0
        while guard < 128:
            guard += 1
            if cur.exists() and cur.is_dir() and not _has_deleted_self_or_ancestor(cur):
                norm = _norm_path(str(cur))
                candidates[_path_key(norm)] = Path(norm)
                return
            parent = cur.parent
            if parent == cur:
                if cur.exists() and cur.is_dir():
                    norm = _norm_path(str(cur))
                    candidates[_path_key(norm)] = Path(norm)
                return
            cur = parent

    for rp in removed_paths:
        s = str(rp or "").strip()
        if not s:
            continue
        p = Path(s).expanduser()
        try:
            p = p.resolve()
        except OSError:
            pass
        _add_nearest_surviving(p.parent)

    for pp in (partial_paths or []):
        s = str(pp or "").strip()
        if not s:
            continue
        p = Path(s).expanduser()
        try:
            p = p.resolve()
        except OSError:
            pass
        _add_nearest_surviving(p if p.is_dir() else p.parent)

    if not candidates:
        return []

    # Sort shallowest (fewest path parts) first so higher directories always subsume descendants
    ordered = sorted(candidates.items(), key=lambda kv: (len(kv[1].parts), kv[0]))
    independent: list[tuple[str, str]] = []
    for ck, cpath in ordered:
        if any(_is_same_or_inside(ck, kept_k) for kept_k, _ in independent):
            continue
        independent.append((ck, _norm_path(str(cpath))))

    return [p for _, p in independent]


def _append_audit(entry: dict[str, Any], state_dir: Path | None = None) -> None:
    base = (state_dir or default_state_dir()).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    audit_path = base / "cleanup_audit.jsonl"
    try:
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def cleanup_paths(
    paths: list[str],
    *,
    mode: str = "recycle_bin",
    dry_run: bool = True,
    confirm: bool = False,
    store: ScanStore | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Preview or execute safe cleanup of one or more file/folder paths.

    Defaults to `mode="recycle_bin"` and `dry_run=True`. Actual deletion requires
    `dry_run=False` AND `confirm=True`.
    """
    clean_mode = (mode or "recycle_bin").strip().lower()
    if clean_mode not in ("recycle_bin", "permanent"):
        return {"status": "error", "error": f"Invalid cleanup mode '{mode}'. Use 'recycle_bin' or 'permanent'."}

    if not paths:
        return {"status": "error", "error": "No paths provided."}

    unique_paths = list(dict.fromkeys(str(p).strip() for p in paths if str(p).strip()))
    items: list[dict[str, Any]] = []
    total_reclaim = 0
    blocked_count = 0

    for raw in unique_paths:
        p = Path(raw).expanduser()
        exists = p.exists() or p.is_symlink()
        allowed, reason = check_path_safety(p)
        if not exists:
            items.append(
                {
                    "path": str(p),
                    "exists": False,
                    "allowed": False,
                    "reason": "Path does not exist",
                    "size_bytes": 0,
                    "size_human": "0 B",
                    "item_count": 0,
                }
            )
            blocked_count += 1
            continue
        if not allowed:
            items.append(
                {
                    "path": str(p.resolve()),
                    "exists": True,
                    "allowed": False,
                    "reason": reason,
                    "size_bytes": 0,
                    "size_human": "0 B",
                    "item_count": 0,
                }
            )
            blocked_count += 1
            continue

        sz, cnt, capped = _measure_path_quick(p)
        total_reclaim += sz
        items.append(
            {
                "path": str(p.resolve()),
                "name": p.name,
                "is_dir": p.is_dir() and not p.is_symlink(),
                "exists": True,
                "allowed": True,
                "reason": "ok",
                "size_bytes": sz,
                "size_human": format_bytes(sz),
                "item_count": cnt,
                "count_estimate_capped": capped,
            }
        )

    if dry_run or not confirm:
        return {
            "status": "dry_run",
            "mode": clean_mode,
            "dry_run": True,
            "confirm_required": not confirm,
            "item_count": len(items),
            "eligible_count": sum(1 for i in items if i["allowed"]),
            "blocked_count": blocked_count,
            "reclaimable_bytes": total_reclaim,
            "reclaimable_human": format_bytes(total_reclaim),
            "items": items,
            "message": (
                f"Dry-run preview: {sum(1 for i in items if i['allowed'])} path(s) ready "
                f"({format_bytes(total_reclaim)}) via {clean_mode}. Pass dry_run=False and confirm=True to execute."
            ),
        }

    # Execute verified cleanup
    removed_paths: list[str] = []
    partial_paths: list[str] = []
    reclaimed_actual = 0
    errors: list[dict[str, str]] = []
    for item in items:
        if not item["allowed"]:
            continue
        tp = Path(item["path"])
        ok, msg = move_to_trash(tp) if clean_mode == "recycle_bin" else _permanent_delete(tp)
        item["executed"] = ok
        item["result"] = msg
        if ok:
            removed_paths.append(item["path"])
            reclaimed_actual += int(item["size_bytes"])
        else:
            errors.append({"path": item["path"], "error": msg})
            if tp.exists() and tp.is_dir():
                partial_paths.append(item["path"])

    rescan_roots = compute_post_cleanup_rescan_roots(removed_paths, partial_paths=partial_paths)

    if removed_paths and store is not None:
        store.remove_paths_from_scans(removed_paths)

    audit_entry = {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "mode": clean_mode,
        "removed_count": len(removed_paths),
        "reclaimed_bytes": reclaimed_actual,
        "reclaimed_human": format_bytes(reclaimed_actual),
        "removed_paths": removed_paths,
        "rescan_roots": rescan_roots,
        "errors": errors,
    }
    _append_audit(audit_entry, state_dir=state_dir)

    summary_error = ""
    if errors:
        first_err = errors[0].get("error") or "Deletion failed"
        summary_error = first_err if len(errors) == 1 else f"{first_err} (+{len(errors) - 1} more error(s))"

    out: dict[str, Any] = {
        "status": "completed" if not errors else ("partial" if removed_paths else "error"),
        "mode": clean_mode,
        "dry_run": False,
        "removed_count": len(removed_paths),
        "blocked_count": blocked_count,
        "error_count": len(errors),
        "reclaimed_bytes": reclaimed_actual,
        "reclaimed_human": format_bytes(reclaimed_actual),
        "rescan_roots": rescan_roots,
        "items": items,
        "errors": errors,
    }
    if summary_error:
        out["error"] = summary_error
    return out


def reveal_in_explorer(path: str) -> dict[str, Any]:
    """Open a folder or select/highlight a file in the OS file manager."""
    target = Path(path).expanduser()
    try:
        resolved = target.resolve()
    except OSError as exc:
        return {"opened": False, "error": str(exc)}
    if not resolved.exists():
        return {"opened": False, "error": f"Path does not exist: {resolved}"}

    # Detect isolated Windows desktop (e.g. when daemon was spawned from an agent sandbox shell)
    isolated_warning = ""
    if sys.platform == "win32":
        try:
            from .desktop_app import get_desktop_session_info

            desk = get_desktop_session_info()
            if not desk.get("is_interactive_default", True):
                isolated_warning = (
                    f"Daemon is running on isolated desktop '{desk.get('desktop_name')}'. "
                    "Start the Disk Space daemon from your own terminal or Roshi Server Manager for Explorer windows to appear on your desktop."
                )
        except Exception:
            pass

    try:
        if sys.platform == "win32":
            if resolved.is_file():
                # Use explicit Windows command-line quoting because explorer.exe parses /select,"<path>" literally
                subprocess.Popen(f'explorer.exe /select,"{resolved}"')
            else:
                os.startfile(str(resolved))  # type: ignore[attr-defined]
            out: dict[str, Any] = {"opened": not bool(isolated_warning), "path": str(resolved), "platform": "windows"}
            if isolated_warning:
                out["isolated_desktop"] = True
                out["warning"] = isolated_warning
            return out
        if sys.platform == "darwin":
            args = ["open", "-R", str(resolved)] if resolved.is_file() else ["open", str(resolved)]
            subprocess.Popen(args)
            return {"opened": True, "path": str(resolved), "platform": "macos"}
        folder = str(resolved.parent if resolved.is_file() else resolved)
        subprocess.Popen(["xdg-open", folder])
        return {"opened": True, "path": folder, "platform": "linux"}
    except Exception as exc:
        return {"opened": False, "path": str(resolved), "error": str(exc)}
