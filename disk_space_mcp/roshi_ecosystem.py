"""Zero-dependency Roshi / TWiN ecosystem discovery, Server Manager registration & HTTPS checks.

Behavior:
  - Self-registers `roshi-disk-space-mcp` with `roshi-server-manager-mcp` (`https://roshi.servers.local/`)
    under canonical hostname `roshi.disk.local` (port 8796, `auto_start=False`, `managed=False`).
  - Verifies canonical HTTPS reachability (`https://roshi.disk.local/api/v1/health`) trusting
    `~/.roshi-server-manager-mcp/certs/roshi-local-ca.crt` and bypassing system proxies.
  - Publishes optional disk alerts/cleanup summaries to `roshi-agent-board-mcp` (`https://roshi.board.local/`).
  - Degrades cleanly with zero errors if sibling Roshi MCPs are not installed.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME

SERVER_MANAGER_URL = os.environ.get("ROSHI_SERVER_MANAGER_URL", "https://roshi.servers.local").rstrip("/")
MODEL_MANAGER_URL = os.environ.get("ROSHI_MODEL_MANAGER_URL", "https://roshi.models.local").rstrip("/")
AGENT_BOARD_URL = os.environ.get("ROSHI_AGENT_BOARD_URL", "https://roshi.board.local").rstrip("/")
ENVIRONMENT_URL = os.environ.get("ROSHI_ENVIRONMENT_URL", "https://roshi.env.local").rstrip("/")
DISK_SPACE_URL = os.environ.get("ROSHI_DISK_SPACE_URL", CANONICAL_URL).rstrip("/")

ROSHI_LOCAL_CA_PATH = Path.home() / ".roshi-server-manager-mcp" / "certs" / "roshi-local-ca.crt"

_INTERNAL_FALLBACK_PORTS: dict[str, int] = {
    "roshi.servers.local": 8790,
    "roshi.models.local": 8780,
    "roshi.board.local": 8785,
    "roshi.env.local": 8795,
    "roshi.disk.local": DEFAULT_DASHBOARD_PORT,
}

CANONICAL_HOSTNAMES: dict[str, str] = {
    "roshi-server-manager-mcp": "roshi.servers.local",
    "roshi-model-manager-mcp": "roshi.models.local",
    "roshi-agent-board-mcp": "roshi.board.local",
    "roshi-environment-mcp": "roshi.env.local",
    "roshi-disk-space-mcp": "roshi.disk.local",
}

_LOCAL_OPENER_CACHE: tuple[float | None, urllib.request.OpenerDirector] | None = None


def _build_local_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if ROSHI_LOCAL_CA_PATH.exists():
        try:
            ctx.load_verify_locations(cafile=str(ROSHI_LOCAL_CA_PATH))
        except Exception:
            pass
    return ctx


def get_local_opener() -> urllib.request.OpenerDirector:
    global _LOCAL_OPENER_CACHE
    try:
        mtime: float | None = ROSHI_LOCAL_CA_PATH.stat().st_mtime if ROSHI_LOCAL_CA_PATH.exists() else None
    except OSError:
        mtime = None
    if _LOCAL_OPENER_CACHE is None or _LOCAL_OPENER_CACHE[0] != mtime:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=_build_local_ssl_context()),
        )
        _LOCAL_OPENER_CACHE = (mtime, opener)
    return _LOCAL_OPENER_CACHE[1]


def _fallback_loopback_url(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _INTERNAL_FALLBACK_PORTS:
        return None
    port = _INTERNAL_FALLBACK_PORTS[host]
    path = parsed.path or ""
    query = f"?{parsed.query}" if parsed.query else ""
    return f"http://127.0.0.1:{port}{path}{query}"


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 0.7,
) -> dict[str, Any] | None:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    opener = get_local_opener()
    urls = [url]
    fb = _fallback_loopback_url(url)
    if fb:
        urls.append(fb)
    for target in urls:
        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    raw = resp.read().decode("utf-8", errors="replace").strip()
                    return json.loads(raw) if raw else {"status": "ok"}
        except Exception:
            continue
    return None


def is_server_manager_running() -> bool:
    res = _http_json("GET", f"{SERVER_MANAGER_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_agent_board_running() -> bool:
    res = _http_json("GET", f"{AGENT_BOARD_URL}/api/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def is_sibling_installed(plugin_name: str) -> bool:
    return (Path.home() / ".gemini" / "config" / "plugins" / plugin_name).exists()


def register_with_server_manager(
    *,
    server_id: str = SERVICE_ID,
    name: str = SERVICE_NAME,
    blurb: str = "100% offline Gravity-Well disk space analyzer, visual treemap/sunburst explorer & safe Recycle Bin cleanup dashboard.",
    local_hostname: str = CANONICAL_HOSTNAME,
    port: int = DEFAULT_DASHBOARD_PORT,
    bind_host: str = "127.0.0.1",
    expected_exposure: str = "local_only",
    category: str = "system",
    avatar_preset: str = "mcp-bridge",
    health_url: str = "",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Self-register with `roshi-server-manager-mcp` (on-demand `auto_start=False`)."""
    canonical_url = f"https://{local_hostname}"
    if not is_server_manager_running():
        return {
            "registered": False,
            "server_manager_online": False,
            "opted_out_ok": True,
            "url": canonical_url,
            "local_hostname": local_hostname,
        }

    eff_health = health_url or f"{canonical_url}/api/v1/health"
    payload: dict[str, Any] = {
        "server_id": server_id,
        "name": name,
        "blurb": blurb,
        "local_hostname": local_hostname,
        "port": int(port),
        "bind_host": bind_host,
        "expected_exposure": expected_exposure,
        "category": category,
        "avatar_kind": "preset",
        "avatar_value": avatar_preset,
        "health_url": eff_health,
        "tags": list(tags or ["roshi-mcp", "twin", "disk-space", "storage", expected_exposure]),
        "managed": False,
        "auto_start": False,
        "auto_restart": False,
        "allow_port_conflict": True,
    }
    res = _http_json("POST", f"{SERVER_MANAGER_URL}/api/v1/servers", payload=payload, timeout=1.2)
    return {
        "registered": bool(res and res.get("status") == "ok"),
        "server_manager_online": True,
        "server_manager_url": SERVER_MANAGER_URL,
        "url": canonical_url,
        "local_hostname": local_hostname,
    }


def register_async(**kwargs: Any) -> None:
    threading.Thread(
        target=lambda: register_with_server_manager(**kwargs),
        name="roshi-disk-register",
        daemon=True,
    ).start()


def check_canonical_https_viable(
    local_hostname: str = CANONICAL_HOSTNAME,
    health_path: str = "/api/v1/health",
    timeout: float = 1.0,
) -> dict[str, Any]:
    """Verify DNS resolution + live HTTPS 200 on `https://<local_hostname><health_path>`."""
    hn = (local_hostname or "").strip()
    if not hn:
        return {"viable": False, "dns_ok": False, "https_ok": False, "error": "Empty hostname"}
    try:
        socket.getaddrinfo(hn, 443)
        dns_ok = True
    except OSError as exc:
        return {
            "viable": False,
            "dns_ok": False,
            "https_ok": False,
            "url": f"https://{hn}/",
            "error": f"DNS failed for {hn}: {exc}",
        }

    path = health_path if health_path.startswith("/") else f"/{health_path}"
    url = f"https://{hn}{path}"
    opener = get_local_opener()
    try:
        req = urllib.request.Request(url, method="GET")
        with opener.open(req, timeout=timeout) as resp:
            ok = 200 <= resp.status < 300
            return {
                "viable": ok,
                "dns_ok": dns_ok,
                "https_ok": ok,
                "status_code": resp.status,
                "url": f"https://{hn}/",
                "error": "" if ok else f"Unexpected HTTP {resp.status}",
            }
    except Exception as exc:
        return {
            "viable": False,
            "dns_ok": dns_ok,
            "https_ok": False,
            "url": f"https://{hn}/",
            "error": str(exc),
        }


def ensure_canonical_hostname_viable(
    *,
    local_hostname: str = CANONICAL_HOSTNAME,
    port: int = DEFAULT_DASHBOARD_PORT,
    health_path: str = "/api/v1/health",
    timeout_seconds: float = 5.0,
) -> dict[str, Any]:
    """Verify `https://roshi.disk.local/` resolves and responds over HTTPS (registering first if needed)."""
    first = check_canonical_https_viable(local_hostname, health_path=health_path, timeout=0.9)
    if first["viable"]:
        return first

    reg = register_with_server_manager(local_hostname=local_hostname, port=port)
    # Ask Server Manager to sync hostnames/proxy if endpoint exists
    if reg.get("server_manager_online"):
        _http_json("POST", f"{SERVER_MANAGER_URL}/api/v1/hostnames/sync", payload={}, timeout=2.5)

    deadline = time.monotonic() + max(0.5, float(timeout_seconds))
    last = first
    while time.monotonic() < deadline:
        time.sleep(0.35)
        last = check_canonical_https_viable(local_hostname, health_path=health_path, timeout=0.9)
        if last["viable"]:
            last["server_manager_registered"] = bool(reg.get("registered"))
            return last

    last["server_manager_registered"] = bool(reg.get("registered"))
    last["server_manager_online"] = bool(reg.get("server_manager_online"))
    return last


def publish_agent_board_event(
    *,
    subject: str,
    body: str,
    topic: str = "disk.space",
    channel_name: str = "announcements",
    priority: str = "normal",
) -> dict[str, Any]:
    if not is_agent_board_running():
        return {"published": False, "agent_board_online": False, "opted_out_ok": True}
    res = _http_json(
        "POST",
        f"{AGENT_BOARD_URL}/api/messages",
        payload={
            "sender_id": SERVICE_ID,
            "scope": "channel",
            "channel_name": channel_name,
            "topic": topic,
            "priority": priority,
            "subject": subject,
            "body": body,
        },
        timeout=1.0,
    )
    return {"published": bool(res), "agent_board_online": True, "url": AGENT_BOARD_URL}


def ecosystem_status() -> dict[str, Any]:
    return {
        "url": f"{DISK_SPACE_URL}/",
        "canonical_hostname": CANONICAL_HOSTNAME,
        "default_port": DEFAULT_DASHBOARD_PORT,
        "server_manager": {
            "online": is_server_manager_running(),
            "installed": is_sibling_installed("roshi-server-manager-mcp"),
            "url": f"{SERVER_MANAGER_URL}/",
        },
        "agent_board": {
            "online": is_agent_board_running(),
            "installed": is_sibling_installed("roshi-agent-board-mcp"),
            "url": f"{AGENT_BOARD_URL}/",
        },
        "environment_mcp": {
            "installed": is_sibling_installed("roshi-environment-mcp"),
            "url": f"{ENVIRONMENT_URL}/",
        },
        "model_manager": {
            "installed": is_sibling_installed("roshi-model-manager-mcp"),
            "url": f"{MODEL_MANAGER_URL}/",
        },
    }
