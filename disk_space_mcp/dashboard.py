"""Offline Local Sanctuary Dashboard & REST HTTP Daemon (`https://roshi.disk.local/`).

Zero third-party web frameworks — built on Python stdlib `ThreadingHTTPServer`.
Security contract:
  - Binds strictly to `127.0.0.1` by default (`local_only`).
  - Opt-in `intranet` mode requires `Authorization: Bearer <token>` for non-loopback requests.
  - Serves PWA manifest (`/manifest.webmanifest`), Service Worker (`/sw.js`), and local assets
    (`/assets/logo.png`, `/assets/mokugyo.png`, `/assets/mokugyo-mallet.png`) 100% offline.
"""

from __future__ import annotations

import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .cleanup import cleanup_paths, reveal_in_explorer
from .desktop_app import (
    SERVICE_WORKER_JS,
    build_manifest_json,
    dismiss_app_install_prompt,
    get_app_status,
    install_local_desktop_app,
    open_dashboard_window,
    render_app_install_widget,
)
from .hosting import (
    get_effective_bearer_token,
    get_hosting_info,
    is_loopback_request,
    load_hosting_config,
    reveal_bearer_token,
    set_hosting_mode,
    verify_bearer_token,
)
from .resources import get_memory_snapshot
from .roshi_ecosystem import ecosystem_status, register_with_server_manager
from .scanner import ScanManager, find_duplicate_files, list_volumes
from .store import ScanStore

_PKG_DIR = Path(__file__).resolve().parent
_ASSETS_DIR = _PKG_DIR.parent / "assets"
_UI_TEMPLATE_PATH = _PKG_DIR / "dashboard_ui.html"


def render_dashboard_html() -> str:
    raw = _UI_TEMPLATE_PATH.read_text(encoding="utf-8")
    return raw.replace("__APP_INSTALL_WIDGET__", render_app_install_widget())


def is_daemon_running(port: int = DEFAULT_DASHBOARD_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.2):
            pass
    except OSError:
        return False
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{int(port)}/api/v1/health", timeout=0.5) as resp:
            if not (200 <= resp.status < 300):
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return isinstance(data, dict) and data.get("service") == SERVICE_ID
    except Exception:
        return False


def daemon_api_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    port: int = DEFAULT_DASHBOARD_PORT,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """Internal loopback proxy to the running local dashboard daemon (returns None if daemon unreachable)."""
    if not is_daemon_running(port):
        return None
    url = f"http://127.0.0.1:{int(port)}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def ensure_dashboard_daemon_running(port: int = DEFAULT_DASHBOARD_PORT, wait_seconds: float = 4.0) -> bool:
    if is_daemon_running(port):
        return True
    repo_root = _PKG_DIR.parent
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else str(repo_root)
    launch_py = sys.executable
    try:
        from .process_identity import ensure_branded_launcher

        venv_dir = Path(sys.executable).resolve().parent.parent
        if not (venv_dir / "pyvenv.cfg").exists():
            cand = Path.home() / ".cache" / "roshi-disk-space-mcp" / "venv"
            if (cand / "pyvenv.cfg").exists():
                venv_dir = cand
        logo_png = repo_root / "assets" / "logo.png"
        branded_exe, extra_env = ensure_branded_launcher(
            plugin_id="roshi-disk-space-mcp",
            display_name="Roshi's Disk Space MCP",
            venv_dir=venv_dir,
            logo_png_path=logo_png if logo_png.exists() else None,
        )
        if branded_exe.exists():
            launch_py = str(branded_exe)
            env.update(extra_env)
    except Exception:
        pass
    run_cli = repo_root / "run_cli.py"
    if run_cli.is_file():
        cmd = [launch_py, str(run_cli), "serve", "--port", str(int(port))]
    else:
        cmd = [launch_py, "-m", "disk_space_mcp.cli", "serve", "--port", str(int(port))]
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "cwd": str(repo_root),
        "env": env,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    except Exception:
        return False
    deadline = time.monotonic() + max(0.5, float(wait_seconds))
    while time.monotonic() < deadline:
        if is_daemon_running(port):
            return True
        time.sleep(0.18)
    return False


class DiskSpaceDashboardServer:
    """Thread-safe local HTTP daemon powering the offline Gravity Well dashboard and REST API."""

    def __init__(
        self,
        *,
        host: str | None = None,
        port: int = DEFAULT_DASHBOARD_PORT,
        store: ScanStore | None = None,
        scanner: ScanManager | None = None,
    ) -> None:
        self.store = store or ScanStore()
        self.scanner = scanner or ScanManager(self.store)
        cfg = load_hosting_config(self.store.state_dir)
        self.port = int(port)
        self.boot_id = uuid.uuid4().hex[:12]
        self.host = host or ("0.0.0.0" if cfg.get("mode") == "intranet" else "127.0.0.1")
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _is_authorized(self) -> bool:
                if is_loopback_request(self.client_address[0], self.headers):
                    return True
                cfg = load_hosting_config(parent.store.state_dir)
                if cfg.get("mode") != "intranet":
                    return False
                if not cfg.get("require_auth", True):
                    return True
                tok = get_effective_bearer_token(parent.store.state_dir)
                return verify_bearer_token(str(self.headers.get("Authorization") or ""), tok)

            def _send_json(self, payload: Any, status: int = 200) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_bytes(self, data: bytes, content_type: str, status: int = 200, cache: str = "no-cache") -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache)
                self.end_headers()
                self.wfile.write(data)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0 or length > 2_000_000:
                    return {}
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    val = json.loads(raw)
                    return val if isinstance(val, dict) else {}
                except Exception:
                    return {}

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)

                if path == "/api/v1/health":
                    with parent.scanner._lock:
                        active_ids = [
                            sid for sid, s in parent.scanner._active.items() if s.status in ("running", "finalizing")
                        ]
                    self._send_json(
                        {
                            "status": "ok",
                            "service": SERVICE_ID,
                            "name": SERVICE_NAME,
                            "version": __version__,
                            "boot_id": parent.boot_id,
                            "active_scan_count": len(active_ids),
                            "active_scan_ids": active_ids,
                            "canonical_url": f"{CANONICAL_URL}/",
                            "local_hostname": CANONICAL_HOSTNAME,
                            "port": parent.port,
                        }
                    )
                    return

                if path == "/manifest.webmanifest":
                    self._send_bytes(
                        json.dumps(build_manifest_json()).encode("utf-8"),
                        "application/manifest+json; charset=utf-8",
                    )
                    return

                if path == "/sw.js":
                    self._send_bytes(SERVICE_WORKER_JS.encode("utf-8"), "application/javascript; charset=utf-8")
                    return

                if path.startswith("/assets/"):
                    fname = Path(path[len("/assets/") :]).name
                    asset = (_ASSETS_DIR / fname).resolve()
                    if asset.parent == _ASSETS_DIR.resolve() and asset.is_file():
                        ctype, _ = mimetypes.guess_type(str(asset))
                        self._send_bytes(asset.read_bytes(), ctype or "application/octet-stream", cache="public, max-age=3600")
                        return
                    self._send_json({"error": "Asset not found"}, status=404)
                    return

                if not self._is_authorized():
                    self._send_json({"error": "Unauthorized. Intranet access requires Bearer token."}, status=401)
                    return

                if path in ("/", "/index.html"):
                    self._send_bytes(render_dashboard_html().encode("utf-8"), "text/html; charset=utf-8")
                    return

                if path == "/api/v1/volumes":
                    self._send_json(
                        {
                            "volumes": list_volumes(),
                            "memory": get_memory_snapshot(),
                            "default_path": str(Path.home()),
                        }
                    )
                    return

                if path == "/api/v1/scans":
                    payload = parent.scanner.get_status()
                    payload["boot_id"] = parent.boot_id
                    self._send_json(payload)
                    return

                if path.startswith("/api/v1/scans/"):
                    parts = [p for p in path.split("/") if p]
                    # /api/v1/scans/<scan_id>[/<subroute>]
                    if len(parts) == 4:
                        self._send_json(parent.scanner.get_status(parts[3]))
                        return
                    if len(parts) == 5:
                        scan_id, sub = parts[3], parts[4]
                        target_path = (qs.get("path") or [None])[0]
                        if sub == "explore":
                            lim = int((qs.get("limit") or ["120"])[0])
                            live = parent.scanner.get_live_explore(scan_id, target_path, limit=lim)
                            if live is not None:
                                self._send_json(live)
                            else:
                                self._send_json(parent.store.explore_path(scan_id, target_path, limit=lim))
                            return
                        if sub == "tree":
                            md = int((qs.get("max_depth") or ["3"])[0])
                            self._send_json(parent.store.get_hierarchy_tree(scan_id, target_path, max_depth=md))
                            return
                        if sub == "heavy":
                            lim = int((qs.get("limit") or ["30"])[0])
                            stale = int((qs.get("stale_days") or ["180"])[0])
                            self._send_json(parent.store.get_heavy_items(scan_id, target_path, limit=lim, stale_days=stale))
                            return
                        if sub == "bloat":
                            min_mb = float((qs.get("min_size_mb") or ["20"])[0])
                            self._send_json(parent.store.find_bloat_hotspots(scan_id, target_path, min_size_mb=min_mb))
                            return
                        if sub == "duplicates":
                            min_mb = float((qs.get("min_size_mb") or ["5"])[0])
                            match_mode = str((qs.get("match_mode") or ["size_ext"])[0]).strip().lower()
                            verify_raw = str((qs.get("verify_sha256") or ["false"])[0]).strip().lower()
                            verify_sha = verify_raw in ("1", "true", "yes")
                            self._send_json(
                                find_duplicate_files(
                                    parent.store,
                                    scan_id,
                                    target_path,
                                    min_size_mb=min_mb,
                                    match_mode=match_mode,
                                    verify_sha256=verify_sha,
                                )
                            )
                            return
                        if sub == "search":
                            q = (qs.get("q") or [""])[0]
                            cat = (qs.get("category") or [""])[0]
                            self._send_json({"results": parent.store.search_nodes(scan_id, query=q, category=cat)})
                            return

                if path == "/api/v1/hosting":
                    self._send_json(get_hosting_info(port=parent.port, state_dir=parent.store.state_dir, running=True))
                    return

                if path == "/api/v1/hosting/token":
                    if not is_loopback_request(self.client_address[0], self.headers):
                        self._send_json({"error": "Token reveal is loopback-only."}, status=403)
                        return
                    self._send_json(reveal_bearer_token(parent.store.state_dir))
                    return

                if path == "/api/v1/app/status":
                    self._send_json(get_app_status(state_dir=parent.store.state_dir))
                    return

                if path == "/api/v1/ecosystem":
                    self._send_json(ecosystem_status())
                    return

                self._send_json({"error": f"Not found: {path}"}, status=HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path

                if not self._is_authorized():
                    self._send_json({"error": "Unauthorized"}, status=401)
                    return

                body = self._read_json()

                if path == "/api/v1/scan":
                    raw_target = str(body.get("path") or "").strip() or "~"
                    target = str(Path(raw_target).expanduser())
                    profile = str(body.get("resource_profile") or "balanced")
                    max_depth = int(body.get("max_depth") or 0)
                    wait = bool(body.get("wait", False))
                    res = parent.scanner.start_scan(target, resource_profile=profile, max_depth=max_depth, wait=wait)
                    self._send_json(res, status=200 if res.get("status") != "error" else 400)
                    return

                if path.startswith("/api/v1/scans/"):
                    parts = [p for p in path.split("/") if p]
                    if len(parts) == 5:
                        scan_id, action = parts[3], parts[4]
                        if action == "cancel":
                            self._send_json(parent.scanner.cancel_scan(scan_id))
                            return
                        if action == "pause":
                            self._send_json(parent.scanner.pause_scan(scan_id))
                            return
                        if action == "resume":
                            profile = str(body.get("resource_profile") or "").strip() or None
                            wait = bool(body.get("wait", False))
                            res = parent.scanner.resume_scan(scan_id, resource_profile=profile, wait=wait)
                            self._send_json(res, status=200 if res.get("status") != "error" else 400)
                            return
                        if action == "profile":
                            profile = str(body.get("resource_profile") or "balanced").strip()
                            res = parent.scanner.set_scan_profile(scan_id, profile)
                            self._send_json(res, status=200 if res.get("updated") else 400)
                            return
                        if action == "discard":
                            deleted = parent.store.delete_scan(scan_id)
                            self._send_json({"discarded": deleted, "scan_id": scan_id})
                            return

                if path == "/api/v1/cleanup":
                    paths = body.get("paths") or []
                    mode = str(body.get("mode") or "recycle_bin")
                    dry_run = bool(body.get("dry_run", True))
                    confirm = bool(body.get("confirm", False))
                    res = cleanup_paths(
                        paths,
                        mode=mode,
                        dry_run=dry_run,
                        confirm=confirm,
                        store=parent.store,
                        state_dir=parent.store.state_dir,
                    )
                    self._send_json(res, status=200 if res.get("status") != "error" else 400)
                    return

                if path == "/api/v1/reveal":
                    target = str(body.get("path") or "").strip()
                    self._send_json(reveal_in_explorer(target))
                    return

                if path == "/api/v1/hosting":
                    action = str(body.get("action") or "status").strip().lower()
                    if action == "enable_intranet":
                        info = set_hosting_mode("intranet", port=parent.port, state_dir=parent.store.state_dir, running=True)
                    elif action == "disable_intranet":
                        info = set_hosting_mode("local_only", port=parent.port, state_dir=parent.store.state_dir, running=True)
                    elif action == "rotate_token":
                        cur = load_hosting_config(parent.store.state_dir)
                        info = set_hosting_mode(cur.get("mode", "local_only"), rotate_token=True, port=parent.port, state_dir=parent.store.state_dir, running=True)
                    else:
                        info = get_hosting_info(port=parent.port, state_dir=parent.store.state_dir, running=True)
                    self._send_json(info)
                    return

                if path == "/api/v1/app/open":
                    if not is_loopback_request(self.client_address[0], self.headers):
                        self._send_json({"error": "Loopback only"}, status=403)
                        return
                    res = open_dashboard_window(
                        port=parent.port,
                        state_dir=parent.store.state_dir,
                        ensure_running_fn=lambda: True,
                        allow_daemon_delegation=False,
                        prefer_installed_app=bool(body.get("prefer_installed_app", True)),
                    )
                    self._send_json(res)
                    return

                if path == "/api/v1/app/install":
                    if not is_loopback_request(self.client_address[0], self.headers):
                        self._send_json({"error": "Loopback only"}, status=403)
                        return
                    res = install_local_desktop_app(
                        create_desktop_shortcut=bool(body.get("create_desktop_shortcut", True)),
                        state_dir=parent.store.state_dir,
                    )
                    self._send_json(res, status=200 if res.get("installed") else 400)
                    return

                if path == "/api/v1/app/dismiss-install":
                    self._send_json(dismiss_app_install_prompt(state_dir=parent.store.state_dir))
                    return

                self._send_json({"error": f"Not found: {path}"}, status=HTTPStatus.NOT_FOUND)

        return Handler

    def start(self, blocking: bool = True) -> None:
        from .hosting import LOCAL_HOSTNAME as _LAN_CANON_HOST, get_effective_bearer_token
        from .lan_share import wrap_handler_with_lan_share

        def _lan_state(_h: Any) -> dict[str, Any]:
            hc = load_hosting_config(self.store.state_dir)
            tok = str(get_effective_bearer_token(self.store.state_dir) or hc.get("bearer_token") or "").strip()
            return {
                "intranet_enabled": str(hc.get("mode") or "local_only") == "intranet" or self.host in ("0.0.0.0", "::"),
                "require_auth": bool(hc.get("require_auth", True)),
                "bearer_token": tok,
                "port": int(self.port),
            }

        wrapped_handler = wrap_handler_with_lan_share(
            self._make_handler(),
            service_name="Roshi's Disk Space Analyzer",
            local_hostname=_LAN_CANON_HOST,
            get_state_fn=_lan_state,
        )
        from .lan_share import bind_http_server_with_fallback

        self._httpd, actual_port, _fell_back = bind_http_server_with_fallback(
            ThreadingHTTPServer, self.host, self.port, wrapped_handler
        )
        self.port = actual_port
        self._httpd.daemon_threads = True
        cfg = load_hosting_config(self.store.state_dir)
        register_with_server_manager(
            port=self.port,
            bind_host=self.host,
            expected_exposure=str(cfg.get("mode") or "local_only"),
        )
        if blocking:
            try:
                self._httpd.serve_forever()
            except KeyboardInterrupt:
                self.stop()
        else:
            self._thread = threading.Thread(target=self._httpd.serve_forever, name="roshi-disk-http", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
