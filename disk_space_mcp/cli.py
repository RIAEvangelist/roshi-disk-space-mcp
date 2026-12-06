"""Standalone CLI for Roshi's Disk Space MCP (works with Hermes, scripts, or terminal directly)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_NAME, __version__
from .cleanup import cleanup_paths, reveal_in_explorer
from .dashboard import DiskSpaceDashboardServer, ensure_dashboard_daemon_running, is_daemon_running
from .desktop_app import install_local_desktop_app, open_dashboard_window
from .hosting import get_hosting_info, load_hosting_config, set_hosting_mode
from .scanner import ScanManager, find_duplicate_files, list_volumes
from .store import ScanStore


def _print(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="roshi-disk-space-cli", description=f"{SERVICE_NAME} v{__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("volumes", help="List mounted drives and live utilization")

    p_scan = sub.add_parser("scan", help="Scan a drive or folder")
    p_scan.add_argument("path", help="Directory or drive path to scan")
    p_scan.add_argument("--profile", default="balanced", choices=("gentle", "balanced", "max"))
    p_scan.add_argument("--max-depth", type=int, default=0)

    p_resume = sub.add_parser("resume", help="Resume a paused or interrupted scan from SQLite checkpoint")
    p_resume.add_argument("scan_id", help="Scan ID to resume")
    p_resume.add_argument("--profile", default="", choices=("", "gentle", "balanced", "max"))

    sub.add_parser("scans", help="List saved scan snapshots")

    p_exp = sub.add_parser("explore", help="Explore a scanned folder")
    p_exp.add_argument("--scan-id", default="")
    p_exp.add_argument("--path", default="")
    p_exp.add_argument("--limit", type=int, default=40)

    p_heavy = sub.add_parser("heavy", help="Show largest files and dusty giants")
    p_heavy.add_argument("--scan-id", default="")
    p_heavy.add_argument("--path", default="")
    p_heavy.add_argument("--limit", type=int, default=20)

    p_bloat = sub.add_parser("bloat", help="Detect reclaimable bloat hotspots")
    p_bloat.add_argument("--scan-id", default="")
    p_bloat.add_argument("--min-mb", type=float, default=20.0)

    p_dup = sub.add_parser("duplicates", help="Find exact duplicate files")
    p_dup.add_argument("--scan-id", default="")
    p_dup.add_argument("--min-mb", type=float, default=5.0)

    p_clean = sub.add_parser("cleanup", help="Preview or execute safe cleanup")
    p_clean.add_argument("paths", nargs="+")
    p_clean.add_argument("--mode", default="recycle_bin", choices=("recycle_bin", "permanent"))
    p_clean.add_argument("--execute", action="store_true", help="Actually execute (default is dry-run)")

    p_rev = sub.add_parser("reveal", help="Reveal file or folder in OS file explorer")
    p_rev.add_argument("path")

    p_serve = sub.add_parser("serve", help="Run the local offline dashboard HTTP daemon")
    p_serve.add_argument("--host", default="")
    p_serve.add_argument("--port", type=int, default=DEFAULT_DASHBOARD_PORT)

    sub.add_parser("open-dashboard", help=f"Launch the desktop dashboard app ({CANONICAL_URL}/)")
    sub.add_parser("install-app", help="Install OS Start Menu / Desktop app shortcuts")

    p_host = sub.add_parser("hosting", help="Manage Local-Only vs Intranet (LAN) hosting")
    p_host.add_argument("action", choices=("status", "enable-intranet", "disable-intranet", "rotate-token", "start"))

    args = parser.parse_args(argv)
    store = ScanStore()
    scanner = ScanManager(store)

    def _sid(val: str) -> str | None:
        if val:
            return val
        latest = store.get_latest_scan()
        return str(latest["scan_id"]) if latest else None

    if args.cmd == "volumes":
        _print({"volumes": list_volumes()})
        return 0
    if args.cmd == "scan":
        _print(scanner.start_scan(args.path, resource_profile=args.profile, max_depth=args.max_depth, wait=True))
        return 0
    if args.cmd == "resume":
        _print(scanner.resume_scan(args.scan_id, resource_profile=args.profile or None, wait=True))
        return 0
    if args.cmd == "scans":
        _print(scanner.get_status())
        return 0
    if args.cmd == "explore":
        sid = _sid(args.scan_id)
        _print(store.explore_path(sid, args.path or None, limit=args.limit) if sid else {"error": "No scans found"})
        return 0
    if args.cmd == "heavy":
        sid = _sid(args.scan_id)
        _print(store.get_heavy_items(sid, args.path or None, limit=args.limit) if sid else {"error": "No scans found"})
        return 0
    if args.cmd == "bloat":
        sid = _sid(args.scan_id)
        _print(store.find_bloat_hotspots(sid, min_size_mb=args.min_mb) if sid else {"error": "No scans found"})
        return 0
    if args.cmd == "duplicates":
        sid = _sid(args.scan_id)
        _print(find_duplicate_files(store, sid, min_size_mb=args.min_mb) if sid else {"error": "No scans found"})
        return 0
    if args.cmd == "cleanup":
        _print(
            cleanup_paths(
                args.paths,
                mode=args.mode,
                dry_run=not args.execute,
                confirm=bool(args.execute),
                store=store,
            )
        )
        return 0
    if args.cmd == "reveal":
        _print(reveal_in_explorer(args.path))
        return 0
    if args.cmd == "serve":
        srv = DiskSpaceDashboardServer(host=args.host or None, port=args.port, store=store, scanner=scanner)
        srv.start(blocking=True)
        return 0
    if args.cmd == "open-dashboard":
        _print(
            open_dashboard_window(
                port=DEFAULT_DASHBOARD_PORT,
                state_dir=store.state_dir,
                ensure_running_fn=lambda: ensure_dashboard_daemon_running(DEFAULT_DASHBOARD_PORT),
            )
        )
        return 0
    if args.cmd == "install-app":
        _print(install_local_desktop_app(state_dir=store.state_dir))
        return 0
    if args.cmd == "hosting":
        act = args.action
        if act == "enable-intranet":
            _print(set_hosting_mode("intranet", port=DEFAULT_DASHBOARD_PORT, state_dir=store.state_dir, running=is_daemon_running(DEFAULT_DASHBOARD_PORT)))
        elif act == "disable-intranet":
            _print(set_hosting_mode("local_only", port=DEFAULT_DASHBOARD_PORT, state_dir=store.state_dir, running=is_daemon_running(DEFAULT_DASHBOARD_PORT)))
        elif act == "rotate-token":
            cur = load_hosting_config(store.state_dir)
            _print(set_hosting_mode(cur.get("mode", "local_only"), rotate_token=True, port=DEFAULT_DASHBOARD_PORT, state_dir=store.state_dir, running=is_daemon_running(DEFAULT_DASHBOARD_PORT)))
        elif act == "start":
            ok = ensure_dashboard_daemon_running(DEFAULT_DASHBOARD_PORT)
            _print(get_hosting_info(port=DEFAULT_DASHBOARD_PORT, state_dir=store.state_dir, running=ok))
        else:
            _print(get_hosting_info(port=DEFAULT_DASHBOARD_PORT, state_dir=store.state_dir, running=is_daemon_running(DEFAULT_DASHBOARD_PORT)))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
