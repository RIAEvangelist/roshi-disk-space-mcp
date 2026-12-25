"""Native chromeless desktop app launcher, PWA manifest/SW, and local desktop app installer.

Implements Roshi Ecosystem Rule 12 with zero third-party dependencies:
  - Canonical HTTPS Domain ONLY (`https://roshi.disk.local/`). Pre-open viability check verifies
    DNS + HTTPS 200 before opening any window or creating shortcuts (returns `hostname_not_viable`
    rather than falling back to raw loopback).
  - Prefers launching an already-installed local PWA or Roshi Local Desktop App shortcut first.
  - Otherwise opens Edge/Chrome/Brave in chromeless `--app=https://roshi.disk.local/` (1180x860 centered).
  - Frontend PWA install popup is strictly gated to `https://roshi.disk.local/`.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT
from .roshi_ecosystem import ensure_canonical_hostname_viable
from .store import default_state_dir

APP_NAME = "Roshi's Disk Space"
APP_SHORT_NAME = "Roshi Disk"
APP_DESCRIPTION = "100% Offline Gravity-Well Disk Space Analyzer, Explorer & Safe Cleanup Sanctuary."
APP_CANONICAL_HOSTNAME = CANONICAL_HOSTNAME
APP_CANONICAL_URL = f"https://{CANONICAL_HOSTNAME}/"
APP_DEFAULT_PORT = DEFAULT_DASHBOARD_PORT
_ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
DEFAULT_LOGO_PATH = _ASSETS_DIR / "logo.png"

_STATE_LOCK = threading.Lock()

SERVICE_WORKER_JS = """/* Roshi's Disk Space MCP — Local Offline PWA Service Worker */
self.addEventListener('install', () => { self.skipWaiting(); });
self.addEventListener('activate', (event) => { event.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  event.respondWith(fetch(event.request));
});
"""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _normalize_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _safe_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "", (name or "").strip()) or "Roshi Disk Space"


def _resolve_state_dir(state_dir: Path | str | None = None) -> Path:
    return Path(state_dir).expanduser().resolve() if state_dir is not None else default_state_dir()


def app_install_state_path(state_dir: Path | str | None = None) -> Path:
    return _resolve_state_dir(state_dir) / "app_install.json"


def load_app_install_state(state_dir: Path | str | None = None) -> dict[str, Any]:
    path = app_install_state_path(state_dir)
    with _STATE_LOCK:
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}


def save_app_install_state(data: dict[str, Any], state_dir: Path | str | None = None) -> dict[str, Any]:
    path = app_install_state_path(state_dir)
    payload = dict(data)
    payload["updated_at"] = _now_iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _STATE_LOCK:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    return payload


def get_desktop_session_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "os": sys.platform,
        "desktop_name": "Default",
        "is_interactive_default": True,
        "warning": "",
    }
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            u = ctypes.windll.user32
            k = ctypes.windll.kernel32
            hdesk = u.GetThreadDesktop(k.GetCurrentThreadId())
            buf = ctypes.create_unicode_buffer(256)
            needed = wintypes.DWORD()
            if u.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                dname = buf.value or "Default"
                info["desktop_name"] = dname
                if dname.lower() != "default":
                    info["is_interactive_default"] = False
                    info["warning"] = f"Isolated Windows desktop ('{dname}'); delegating to live daemon."
        except Exception:
            pass
    elif sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        info["desktop_name"] = "headless"
        info["is_interactive_default"] = False
        info["warning"] = "Headless Linux session (no DISPLAY/WAYLAND_DISPLAY)."
    return info


def find_app_mode_browser() -> tuple[str | None, str]:
    if sys.platform == "win32":
        candidates = [
            (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge"),
            (r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge"),
            (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Google Chrome"),
            (r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe", "Google Chrome"),
            (str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"), "Google Chrome"),
            (r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe", "Brave"),
        ]
        for exe, label in candidates:
            if Path(exe).exists():
                return (exe, label)
    elif sys.platform == "darwin":
        for exe, label in (
            ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "Google Chrome"),
            ("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "Microsoft Edge"),
            ("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", "Brave"),
        ):
            if Path(exe).exists():
                return (exe, label)
    else:
        for bin_name, label in (
            ("google-chrome", "Google Chrome"),
            ("chromium", "Chromium"),
            ("microsoft-edge", "Microsoft Edge"),
            ("brave-browser", "Brave"),
        ):
            found = shutil.which(bin_name)
            if found:
                return (found, label)
    return (None, "")


def png_to_ico(png_path: Path, ico_path: Path) -> Path | None:
    if not png_path.exists():
        return None
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        png_bytes = png_path.read_bytes()
        if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        width, height = struct.unpack(">II", png_bytes[16:24])
        w_byte = 0 if width >= 256 else max(1, int(width))
        h_byte = 0 if height >= 256 else max(1, int(height))
        icon_dir = struct.pack("<HHH", 0, 1, 1)
        entry = struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, 32, len(png_bytes), 22)
        ico_path.write_bytes(icon_dir + entry + png_bytes)
        return ico_path
    except Exception:
        return None


def find_installed_pwa_or_app(
    app_name: str = APP_NAME,
    short_name: str = APP_SHORT_NAME,
    canonical_hostname: str = APP_CANONICAL_HOSTNAME,
    state_dir: Path | str | None = None,
) -> dict[str, Any]:
    resolved_state = _resolve_state_dir(state_dir)
    record = load_app_install_state(resolved_state)
    canonical_url = f"https://{canonical_hostname.strip().rstrip('/')}/"
    tokens = [t for t in dict.fromkeys([_normalize_name(app_name), _normalize_name(short_name), _normalize_name(canonical_hostname)]) if len(t) >= 5]

    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(p: Path, kind: str) -> None:
        key = str(p).lower()
        if key not in seen and p.exists():
            seen.add(key)
            found.append((str(p), kind))

    for field in ("shortcut_path", "start_menu_shortcut", "desktop_shortcut"):
        raw = str(record.get(field) or "").strip()
        if raw and Path(raw).exists():
            _add(Path(raw), str(record.get("kind") or "desktop_app"))

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        dirs: list[tuple[Path, str]] = []
        if appdata:
            programs = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            dirs.extend([
                (programs / "Chrome Apps", "pwa"),
                (programs / "Edge Apps", "pwa"),
                (programs / "Roshi Apps", "desktop_app"),
                (programs, "desktop_app"),
            ])
        dirs.append((Path.home() / "Desktop", "desktop_app"))
        for d, kind in dirs:
            if not d.exists():
                continue
            try:
                for sc in d.glob("*.lnk"):
                    if any(tok in _normalize_name(sc.stem) for tok in tokens):
                        _add(sc, kind)
            except OSError:
                pass

    primary = found[0] if found else None
    return {
        "installed": bool(primary),
        "kind": primary[1] if primary else "",
        "shortcut_path": primary[0] if primary else "",
        "shortcuts": [{"path": p, "kind": k} for p, k in found],
        "dismissed": bool(record.get("dismissed", False)),
        "canonical_url": canonical_url,
        "app_name": app_name,
    }


def get_app_status(state_dir: Path | str | None = None) -> dict[str, Any]:
    info = find_installed_pwa_or_app(state_dir=state_dir)
    exe, browser_name = find_app_mode_browser()
    info["browser_available"] = bool(exe)
    info["browser_name"] = browser_name
    info["desktop_session"] = get_desktop_session_info()
    return info


def dismiss_app_install_prompt(state_dir: Path | str | None = None) -> dict[str, Any]:
    cur = load_app_install_state(state_dir)
    cur["dismissed"] = True
    cur["dismissed_at"] = _now_iso()
    save_app_install_state(cur, state_dir=state_dir)
    return get_app_status(state_dir=state_dir)


def install_local_desktop_app(
    *,
    create_desktop_shortcut: bool = True,
    state_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Create OS-native desktop app shortcuts pointing strictly to `https://roshi.disk.local/`."""
    viability = ensure_canonical_hostname_viable(local_hostname=APP_CANONICAL_HOSTNAME, port=APP_DEFAULT_PORT)
    if not viability.get("viable"):
        return {
            "installed": False,
            "status": "hostname_not_viable",
            "canonical_url": APP_CANONICAL_URL,
            "viability": viability,
            "error": (
                f"Cannot install desktop app because {APP_CANONICAL_URL} is not yet reachable over HTTPS. "
                "Sync hostnames & TLS in Roshi's Server Manager (https://roshi.servers.local/) first."
            ),
        }

    exe, browser_name = find_app_mode_browser()
    if not exe:
        return {"installed": False, "error": "No Edge/Chrome/Brave browser found for desktop app shortcut."}

    resolved_state = _resolve_state_dir(state_dir)
    profile_dir = resolved_state / "desktop_app_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    ico_path = png_to_ico(DEFAULT_LOGO_PATH, resolved_state / "roshi-disk-space.ico")
    safe_title = _safe_filename(APP_NAME)
    args = f'--app={APP_CANONICAL_URL} --user-data-dir="{profile_dir}" --window-size=1220,860 --no-first-run'

    created: list[str] = []
    start_menu_sc = ""
    desktop_sc = ""

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        targets: list[tuple[Path, str]] = []
        if appdata:
            roshi_dir = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Roshi Apps"
            roshi_dir.mkdir(parents=True, exist_ok=True)
            targets.append((roshi_dir / f"{safe_title}.lnk", "start_menu"))
        if create_desktop_shortcut:
            targets.append((Path.home() / "Desktop" / f"{safe_title}.lnk", "desktop"))

        for sc_path, slot in targets:
            ps_script = (
                "$ws = New-Object -ComObject WScript.Shell; "
                f"$s = $ws.CreateShortcut('{str(sc_path).replace(chr(39), chr(39)*2)}'); "
                f"$s.TargetPath = '{exe.replace(chr(39), chr(39)*2)}'; "
                f"$s.Arguments = '{args.replace(chr(39), chr(39)*2)}'; "
                f"$s.Description = '{APP_DESCRIPTION.replace(chr(39), chr(39)*2)}'; "
            )
            if ico_path and ico_path.exists():
                ps_script += f"$s.IconLocation = '{str(ico_path).replace(chr(39), chr(39)*2)},0'; "
            ps_script += "$s.Save();"
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], check=True, capture_output=True)
            created.append(str(sc_path))
            if slot == "start_menu":
                start_menu_sc = str(sc_path)
            else:
                desktop_sc = str(sc_path)
    elif sys.platform.startswith("linux"):
        apps_dir = Path.home() / ".local" / "share" / "applications"
        apps_dir.mkdir(parents=True, exist_ok=True)
        df = apps_dir / "roshi-disk-space.desktop"
        df.write_text(
            f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nComment={APP_DESCRIPTION}\n"
            f"Exec={exe} {args}\nIcon={DEFAULT_LOGO_PATH}\nTerminal=false\nCategories=System;Utility;\n",
            encoding="utf-8",
        )
        os.chmod(df, 0o755)
        start_menu_sc = str(df)
        created.append(str(df))

    save_app_install_state(
        {
            "installed": True,
            "kind": "desktop_app",
            "browser": browser_name,
            "canonical_url": APP_CANONICAL_URL,
            "shortcut_path": start_menu_sc or desktop_sc,
            "start_menu_shortcut": start_menu_sc,
            "desktop_shortcut": desktop_sc,
            "dismissed": False,
        },
        state_dir=resolved_state,
    )
    return {
        "installed": True,
        "canonical_url": APP_CANONICAL_URL,
        "browser": browser_name,
        "shortcuts_created": created,
    }


def _promote_window(title_markers: list[str], width: int, height: int) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        markers = [m.upper() for m in title_markers if m]
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        x = max(0, (sw - width) // 2)
        y = max(0, (sh - height) // 2)

        for _ in range(28):
            time.sleep(0.22)
            found: list[int] = []

            def _cb(hwnd: int, _lp: int) -> bool:
                if not user32.IsWindowVisible(hwnd):
                    return True
                n = user32.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                up = buf.value.upper()
                if any(m in up for m in markers):
                    found.append(hwnd)
                return True

            user32.EnumWindows(EnumWindowsProc(_cb), 0)
            if found:
                hwnd = found[0]
                user32.ShowWindow(hwnd, 9)
                user32.SetWindowPos(hwnd, -1, x, y, width, height, 0x0040)
                user32.SetForegroundWindow(hwnd)
                time.sleep(0.18)
                user32.SetWindowPos(hwnd, -2, x, y, width, height, 0x0043)  # HWND_NOTOPMOST
                return
    except Exception:
        pass


def _delegate_open_via_loopback(port: int, prefer_installed_app: bool = True) -> dict[str, Any] | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"http://127.0.0.1:{int(port)}/api/v1/app/open",
        data=json.dumps({"prefer_installed_app": bool(prefer_installed_app)}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=6.0) as resp:
            if 200 <= resp.status < 300:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def open_dashboard_window(
    *,
    port: int = APP_DEFAULT_PORT,
    state_dir: Path | str | None = None,
    ensure_running_fn: Callable[[], bool] | None = None,
    allow_daemon_delegation: bool = True,
    prefer_installed_app: bool = True,
    window_width: int = 1220,
    window_height: int = 860,
) -> dict[str, Any]:
    """Ensure daemon + canonical HTTPS `https://roshi.disk.local/` are live and open desktop app window."""
    resolved_state = _resolve_state_dir(state_dir)
    daemon_running = bool(ensure_running_fn()) if ensure_running_fn is not None else True

    viability = ensure_canonical_hostname_viable(local_hostname=APP_CANONICAL_HOSTNAME, port=port)
    if not viability.get("viable"):
        return {
            "opened": False,
            "status": "hostname_not_viable",
            "url": APP_CANONICAL_URL,
            "canonical_url": APP_CANONICAL_URL,
            "daemon_running": daemon_running,
            "viability": viability,
            "error": (
                f"{APP_CANONICAL_URL} is not resolving or responding over HTTPS yet. "
                "Open Roshi's Server Manager (https://roshi.servers.local/) and sync hostnames & local HTTPS certificates."
            ),
        }

    desk = get_desktop_session_info()
    if not desk.get("is_interactive_default", True):
        if allow_daemon_delegation and daemon_running:
            delegated = _delegate_open_via_loopback(port=port, prefer_installed_app=prefer_installed_app)
            if delegated and delegated.get("opened"):
                return {**delegated, "url": APP_CANONICAL_URL, "canonical_url": APP_CANONICAL_URL}
        return {
            "opened": False,
            "launch_method": f"isolated_desktop:{desk.get('desktop_name', 'unknown')}",
            "url": APP_CANONICAL_URL,
            "canonical_url": APP_CANONICAL_URL,
            "daemon_running": daemon_running,
            "warning": desk.get("warning"),
        }

    installed_info = find_installed_pwa_or_app(state_dir=resolved_state)
    markers = [APP_NAME, APP_SHORT_NAME, APP_CANONICAL_HOSTNAME, "DISK SPACE"]

    if prefer_installed_app and installed_info.get("installed") and installed_info.get("shortcut_path"):
        sc = Path(str(installed_info["shortcut_path"]))
        if sc.exists():
            try:
                if sys.platform == "win32":
                    os.startfile(str(sc))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-a", str(sc)])
                else:
                    subprocess.Popen(["gtk-launch", sc.stem])
                threading.Thread(target=_promote_window, args=(markers, window_width, window_height), daemon=True).start()
                return {
                    "opened": True,
                    "launch_method": f"installed_{installed_info.get('kind', 'desktop_app')}",
                    "shortcut_path": str(sc),
                    "url": APP_CANONICAL_URL,
                    "canonical_url": APP_CANONICAL_URL,
                    "daemon_running": daemon_running,
                }
            except Exception:
                pass

    exe, browser_name = find_app_mode_browser()
    if not exe:
        return {
            "opened": False,
            "launch_method": "no_app_browser_found",
            "url": APP_CANONICAL_URL,
            "canonical_url": APP_CANONICAL_URL,
            "daemon_running": daemon_running,
            "warning": "No Chromium browser found for chromeless --app mode.",
        }

    profile_dir = resolved_state / "desktop_app_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe,
        f"--app={APP_CANONICAL_URL}",
        f"--user-data-dir={profile_dir}",
        f"--window-size={int(window_width)},{int(window_height)}",
        "--new-window",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-proxy-server",
    ]
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True

    subprocess.Popen(cmd, **kwargs)
    threading.Thread(target=_promote_window, args=(markers, window_width, window_height), daemon=True).start()
    return {
        "opened": True,
        "launch_method": f"chromeless_browser:{browser_name}",
        "browser": browser_name,
        "url": APP_CANONICAL_URL,
        "canonical_url": APP_CANONICAL_URL,
        "daemon_running": daemon_running,
    }


def build_manifest_json() -> dict[str, Any]:
    return {
        "name": APP_NAME,
        "short_name": APP_SHORT_NAME,
        "description": APP_DESCRIPTION,
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#08101c",
        "theme_color": "#08101c",
        "icons": [
            {"src": "/assets/logo.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}
        ],
    }


def render_app_install_widget() -> str:
    """Canonical-origin-guarded (`https://roshi.disk.local/` ONLY) native `<dialog>` PWA install prompt."""
    esc_name = html.escape(APP_NAME, quote=True)
    esc_url = html.escape(APP_CANONICAL_URL, quote=True)
    esc_host = html.escape(APP_CANONICAL_HOSTNAME, quote=True)
    return f"""
  <dialog id="roshiAppInstallDialog" class="roshi-dialog" aria-labelledby="roshiAppInstallTitle">
    <div class="roshi-dialog-head">
      <img src="/assets/logo.png" alt="" width="48" height="48" style="object-fit:contain;" onerror="this.style.display='none'" />
      <div>
        <span class="pill-tag">Local Desktop App</span>
        <h1 id="roshiAppInstallTitle" style="font-size:1.12rem;margin:0.15rem 0 0;color:var(--gold-soft);">Install {esc_name} as a Local Desktop App</h1>
      </div>
    </div>
    <p class="muted" style="font-size:0.88rem;line-height:1.5;margin:0.75rem 0;">
      Pin {esc_name} to your Start Menu &amp; Desktop so it launches in its own clean, chromeless window with one click or whenever your AI opens the dashboard.
    </p>
    <div class="meta-strip">100% offline on your machine &bull; Canonical URL: <code>{esc_url}</code></div>
    <div id="roshiAppInstallStatus" role="status" aria-live="polite" style="min-height:1.2rem;font-size:0.82rem;margin:0.55rem 0;"></div>
    <form method="dialog" class="dialog-actions">
      <button type="button" id="roshiAppInstallBtn" class="btn btn-gold" onclick="window.__roshiInstallDesktopApp()">Install Desktop App</button>
      <button type="submit" value="cancel" class="btn btn-ghost" autofocus onclick="window.__roshiDismissInstallModal()">Not now</button>
    </form>
  </dialog>

  <button id="roshiAppInstallPill" class="roshi-app-pill hidden" type="button" onclick="window.__roshiOpenInstallModal()">
    <img src="/assets/logo.png" alt="" width="18" height="18" style="object-fit:contain;" onerror="this.style.display='none'" />
    <span>Install App</span>
  </button>

  <script>
    (function() {{
      const IS_CANONICAL = window.location.protocol === 'https:' && window.location.hostname.toLowerCase() === '{esc_host}';
      const isStandalone = () =>
        (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
        window.navigator.standalone === true;

      if (!IS_CANONICAL) return;

      let deferredPrompt = null;
      if ('serviceWorker' in navigator) {{
        navigator.serviceWorker.register('/sw.js').catch(() => {{}});
      }}
      window.addEventListener('beforeinstallprompt', (e) => {{
        e.preventDefault();
        deferredPrompt = e;
      }});
      window.addEventListener('appinstalled', () => {{
        deferredPrompt = null;
        const d = document.getElementById('roshiAppInstallDialog');
        const p = document.getElementById('roshiAppInstallPill');
        if (d && d.open) d.close();
        if (p) p.classList.add('hidden');
      }});

      let _lastInstallOpener = null;
      window.__roshiOpenInstallModal = function() {{
        const d = document.getElementById('roshiAppInstallDialog');
        if (d && !d.open) {{
          _lastInstallOpener = document.activeElement;
          d.addEventListener('close', function onClose() {{
            d.removeEventListener('close', onClose);
            if (_lastInstallOpener && typeof _lastInstallOpener.focus === 'function' && document.contains(_lastInstallOpener)) {{
              _lastInstallOpener.focus();
            }}
            _lastInstallOpener = null;
          }});
          d.showModal();
        }}
      }};

      window.__roshiDismissInstallModal = async function() {{
        const p = document.getElementById('roshiAppInstallPill');
        if (p && !isStandalone()) p.classList.remove('hidden');
        try {{
          await fetch('/api/v1/app/dismiss-install', {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }}, body: '{{}}' }});
        }} catch (_e) {{}}
      }};

      window.__roshiInstallDesktopApp = async function() {{
        const btn = document.getElementById('roshiAppInstallBtn');
        const st = document.getElementById('roshiAppInstallStatus');
        if (btn) btn.disabled = true;
        if (st) {{ st.style.color = '#38bdf8'; st.textContent = 'Creating local desktop app shortcuts...'; }}
        try {{
          if (deferredPrompt) {{
            try {{ deferredPrompt.prompt(); await deferredPrompt.userChoice; }} catch (_e) {{}}
            deferredPrompt = null;
          }}
          const resp = await fetch('/api/v1/app/install', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ create_desktop_shortcut: true }})
          }});
          const data = await resp.json().catch(() => ({{}}));
          if (!resp.ok || !data.installed) throw new Error(data.error || ('HTTP ' + resp.status));
          if (st) {{ st.style.color = '#34d399'; st.textContent = 'Installed! Added to Start Menu & Desktop.'; }}
          setTimeout(() => {{
            const d = document.getElementById('roshiAppInstallDialog');
            const p = document.getElementById('roshiAppInstallPill');
            if (d && d.open) d.close();
            if (p) p.classList.add('hidden');
          }}, 1000);
        }} catch (err) {{
          if (st) {{ st.style.color = '#f87171'; st.textContent = 'Install failed: ' + err.message; }}
          if (btn) btn.disabled = false;
        }}
      }};

      (async () => {{
        if (isStandalone()) return;
        try {{
          const r = await fetch('/api/v1/app/status');
          if (!r.ok) return;
          const s = await r.json();
          if (s.installed) return;
          const p = document.getElementById('roshiAppInstallPill');
          if (p) p.classList.remove('hidden');
          if (!s.dismissed) setTimeout(() => window.__roshiOpenInstallModal(), 700);
        }} catch (_e) {{}}
      }})();
    }})();
  </script>
"""
