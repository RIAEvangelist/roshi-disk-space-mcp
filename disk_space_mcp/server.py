"""FastMCP server for Roshi's Disk Space MCP (`roshi-disk-space-mcp`).

Exposes 100% offline disk utilization analysis, Gravity-Well & Treemap exploration, smart bloat
detection, lite duplicate scanning, safe Recycle Bin cleanup, hosting control, and native
chromeless desktop dashboard launch (`https://roshi.disk.local/`).
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore[no-redef]

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .cleanup import cleanup_paths as _cleanup_paths
from .cleanup import reveal_in_explorer as _reveal_in_explorer
from .dashboard import daemon_api_request, ensure_dashboard_daemon_running, is_daemon_running
from .desktop_app import get_app_status, open_dashboard_window
from .hosting import get_hosting_info, load_hosting_config, set_hosting_mode
from .resources import compute_resource_budget, get_memory_snapshot
from .roshi_ecosystem import ecosystem_status, register_async
from .scanner import ScanManager, find_duplicate_files as _find_duplicates, list_volumes as _list_volumes
from .store import ScanStore

mcp = _MCPServerClass(SERVICE_ID)
_store = ScanStore()
# If the dashboard daemon is already running, never clobber its live in-progress scans on MCP refresh/restart!
_scanner = ScanManager(_store, cleanup_interrupted=not is_daemon_running(DEFAULT_DASHBOARD_PORT))


def _json_str(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)


def _resolve_scan_id(scan_id: str | None) -> str | None:
    if scan_id and scan_id.strip():
        return scan_id.strip()
    latest = _store.get_latest_scan()
    return str(latest["scan_id"]) if latest else None


@mcp.tool()
def disk_doctor() -> str:
    """Check Roshi's Disk Space MCP health, mounted volumes, RAM headroom, SQLite cache, and sibling Roshi MCP status."""
    return _json_str(
        {
            "service_id": SERVICE_ID,
            "service_name": SERVICE_NAME,
            "version": __version__,
            "canonical_url": f"{CANONICAL_URL}/",
            "local_hostname": CANONICAL_HOSTNAME,
            "dashboard_running": is_daemon_running(DEFAULT_DASHBOARD_PORT),
            "default_budget": compute_resource_budget("balanced").to_dict(),
            "memory": get_memory_snapshot(),
            "volumes": _list_volumes(),
            "store": _store.db_stats(),
            "app_install": get_app_status(state_dir=_store.state_dir),
            "hosting": get_hosting_info(
                port=DEFAULT_DASHBOARD_PORT,
                state_dir=_store.state_dir,
                running=is_daemon_running(DEFAULT_DASHBOARD_PORT),
            ),
            "ecosystem": ecosystem_status(),
        }
    )


@mcp.tool()
def list_volumes() -> str:
    """List all mounted drives and volumes with total, used, free space, filesystem type, and health tier."""
    return _json_str({"volumes": _list_volumes(), "memory": get_memory_snapshot()})


@mcp.tool()
def scan_disk(
    path: str,
    resource_profile: str = "balanced",
    max_depth: int = 0,
    include_hidden: bool = True,
    wait: bool = False,
) -> str:
    """Scan a drive or folder using resource-safe bounded threading (`gentle`, `balanced`, `max`).

    Set `wait=True` for small/medium folders to wait for completion, or `wait=False` (default)
    for whole-drive scans and monitor with `get_scan_status` or the live Gravity Well dashboard.
    """
    if not wait:
        proxied = daemon_api_request(
            "POST",
            "/api/v1/scan",
            {
                "path": path,
                "resource_profile": resource_profile,
                "max_depth": max_depth,
                "wait": False,
            },
        )
        if proxied is not None:
            return _json_str(proxied)
    res = _scanner.start_scan(
        path,
        resource_profile=resource_profile,
        max_depth=max_depth,
        include_hidden=include_hidden,
        wait=wait,
    )
    return _json_str(res)


@mcp.tool()
def get_scan_status(scan_id: str = "") -> str:
    """Check progress of a running scan or list recent completed scan snapshots (reconnects to live daemon if running)."""
    sid = scan_id.strip()
    proxied = daemon_api_request("GET", f"/api/v1/scans/{quote(sid, safe='')}" if sid else "/api/v1/scans")
    if proxied is not None:
        return _json_str(proxied)
    return _json_str(_scanner.get_status(sid or None))


@mcp.tool()
def cancel_scan(scan_id: str) -> str:
    """Cleanly cancel a running disk scan (keeps a resumable SQLite checkpoint unless discarded)."""
    proxied = daemon_api_request("POST", f"/api/v1/scans/{quote(scan_id.strip(), safe='')}/cancel", {})
    if proxied is not None and proxied.get("cancelled"):
        return _json_str(proxied)
    return _json_str(_scanner.cancel_scan(scan_id))


@mcp.tool()
def pause_scan(scan_id: str) -> str:
    """Pause a running disk scan and flush a crash-safe SQLite checkpoint so it can be resumed later even after restart."""
    proxied = daemon_api_request("POST", f"/api/v1/scans/{quote(scan_id.strip(), safe='')}/pause", {})
    if proxied is not None and proxied.get("paused"):
        return _json_str(proxied)
    return _json_str(_scanner.pause_scan(scan_id))


@mcp.tool()
def resume_scan(scan_id: str, resource_profile: str = "", wait: bool = False) -> str:
    """Resume a paused, cancelled, or interrupted disk scan from its saved SQLite checkpoint."""
    if not wait:
        proxied = daemon_api_request(
            "POST",
            f"/api/v1/scans/{quote(scan_id.strip(), safe='')}/resume",
            {"resource_profile": resource_profile.strip(), "wait": False},
        )
        if proxied is not None:
            return _json_str(proxied)
    return _json_str(
        _scanner.resume_scan(
            scan_id,
            resource_profile=resource_profile.strip() or None,
            wait=wait,
        )
    )


@mcp.tool()
def set_scan_profile(scan_id: str, resource_profile: str) -> str:
    """Change scan speed (`gentle`, `balanced`, `max`) live on the fly while running or while paused."""
    proxied = daemon_api_request(
        "POST",
        f"/api/v1/scans/{quote(scan_id.strip(), safe='')}/profile",
        {"resource_profile": resource_profile},
    )
    if proxied is not None and proxied.get("updated"):
        return _json_str(proxied)
    return _json_str(_scanner.set_scan_profile(scan_id, resource_profile))


@mcp.tool()
def explore_directory(scan_id: str = "", path: str = "", limit: int = 80) -> str:
    """Explore any folder in a live or completed scan snapshot with gravity-well weights, breadcrumbs, children, and category breakdown."""
    sid = scan_id.strip()
    if sid:
        q = f"?limit={int(limit)}" + (f"&path={quote(path.strip(), safe='')}" if path.strip() else "")
        proxied = daemon_api_request("GET", f"/api/v1/scans/{quote(sid, safe='')}/explore{q}")
        if proxied is not None and "error" not in proxied:
            return _json_str(proxied)
    resolved = _resolve_scan_id(scan_id)
    if not resolved:
        return _json_str({"error": "No completed scan snapshots found. Run scan_disk first."})
    return _json_str(_store.explore_path(resolved, path.strip() or None, limit=limit))


@mcp.tool()
def get_heavy_items(scan_id: str = "", path: str = "", limit: int = 25, stale_days: int = 180) -> str:
    """List the largest files, heaviest folders, 'dusty giants' (large & stale), and file-age histogram."""
    sid = _resolve_scan_id(scan_id)
    if not sid:
        return _json_str({"error": "No completed scan snapshots found. Run scan_disk first."})
    return _json_str(_store.get_heavy_items(sid, path.strip() or None, limit=limit, stale_days=stale_days))


@mcp.tool()
def find_bloat_hotspots(scan_id: str = "", path: str = "", min_size_mb: float = 20.0, limit: int = 50) -> str:
    """Detect reclaimable caches, node_modules, venvs, build artifacts, logs, dumps, installers, and large disk images."""
    sid = _resolve_scan_id(scan_id)
    if not sid:
        return _json_str({"error": "No completed scan snapshots found. Run scan_disk first."})
    return _json_str(_store.find_bloat_hotspots(sid, path.strip() or None, min_size_mb=min_size_mb, limit=limit))


@mcp.tool()
def find_duplicate_files(
    scan_id: str = "",
    path: str = "",
    min_size_mb: float = 5.0,
    max_groups: int = 50,
    match_mode: str = "size_ext",
    verify_sha256: bool = False,
) -> str:
    """Find duplicate files instantly from the cached SQLite snapshot metadata (`name_size`, `size_ext`, or `size_only`, zero disk I/O by default).

    Set `verify_sha256=True` only if you explicitly want to read files from disk for byte-for-byte SHA-256 verification.
    """
    sid = _resolve_scan_id(scan_id)
    if not sid:
        return _json_str({"error": "No completed scan snapshots found. Run scan_disk first."})
    return _json_str(
        _find_duplicates(
            _store,
            sid,
            path.strip() or None,
            min_size_mb=min_size_mb,
            max_groups=max_groups,
            match_mode=match_mode,
            verify_sha256=verify_sha256,
        )
    )


@mcp.tool()
def cleanup_paths(
    paths: list[str],
    mode: str = "recycle_bin",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Safely preview (dry_run=True default) or clean files/folders via OS Recycle Bin (`recycle_bin`) or `permanent`.

    Protected OS roots and top-level Roshi user vaults are automatically blocked. Actual removal
    requires both `dry_run=False` AND `confirm=True`.
    """
    return _json_str(
        _cleanup_paths(
            paths,
            mode=mode,
            dry_run=dry_run,
            confirm=confirm,
            store=_store,
            state_dir=_store.state_dir,
        )
    )


@mcp.tool()
def reveal_in_explorer(path: str) -> str:
    """Open a directory or highlight a file in Windows Explorer / macOS Finder / Linux file manager."""
    return _json_str(_reveal_in_explorer(path))


@mcp.tool()
def manage_hosting(action: str = "status", require_auth: bool = True) -> str:
    """Control Local-Only vs opt-in Intranet (LAN) hosting (`status`, `enable_intranet`, `disable_intranet`, `start`, `rotate_token`)."""
    act = (action or "status").strip().lower()
    if act == "start":
        running = ensure_dashboard_daemon_running(DEFAULT_DASHBOARD_PORT)
        return _json_str(get_hosting_info(port=DEFAULT_DASHBOARD_PORT, state_dir=_store.state_dir, running=running))
    if act == "enable_intranet":
        return _json_str(
            set_hosting_mode(
                "intranet",
                require_auth=require_auth,
                port=DEFAULT_DASHBOARD_PORT,
                state_dir=_store.state_dir,
                running=is_daemon_running(DEFAULT_DASHBOARD_PORT),
            )
        )
    if act == "disable_intranet":
        return _json_str(
            set_hosting_mode(
                "local_only",
                require_auth=require_auth,
                port=DEFAULT_DASHBOARD_PORT,
                state_dir=_store.state_dir,
                running=is_daemon_running(DEFAULT_DASHBOARD_PORT),
            )
        )
    if act == "rotate_token":
        cur = load_hosting_config(_store.state_dir)
        return _json_str(
            set_hosting_mode(
                str(cur.get("mode") or "local_only"),
                require_auth=require_auth,
                rotate_token=True,
                port=DEFAULT_DASHBOARD_PORT,
                state_dir=_store.state_dir,
                running=is_daemon_running(DEFAULT_DASHBOARD_PORT),
            )
        )
    return _json_str(
        get_hosting_info(
            port=DEFAULT_DASHBOARD_PORT,
            state_dir=_store.state_dir,
            running=is_daemon_running(DEFAULT_DASHBOARD_PORT),
        )
    )


@mcp.tool()
def open_dashboard(prefer_installed_app: bool = True) -> str:
    """Start the local dashboard daemon if needed and open Roshi's Disk Space Gravity Well app at https://roshi.disk.local/."""
    res = open_dashboard_window(
        port=DEFAULT_DASHBOARD_PORT,
        state_dir=_store.state_dir,
        ensure_running_fn=lambda: ensure_dashboard_daemon_running(DEFAULT_DASHBOARD_PORT),
        prefer_installed_app=prefer_installed_app,
    )
    return _json_str(res)


def main() -> None:
    try:
        from .process_identity import apply_current_process_identity
        apply_current_process_identity("roshi-disk-space-mcp", "Roshi's Disk Space MCP")
    except Exception:
        pass
    register_async()
    mcp.run()


if __name__ == "__main__":
    main()
