<!-- mcp-name: io.github.RIAEvangelist/roshi-disk-space-mcp -->

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-disk-space-mcp/">
    <img src="assets/roshi-disk-space-mcp-header.png" alt="Roshi's Disk Space MCP — Offline Gravity-Well Disk Utilization Sanctuary" width="100%" />
  </a>
</p>

<h1 align="center">Roshi's Disk Space MCP</h1>
<p align="center"><strong>100% Offline, Ultra-Lite Gravity-Well Disk Space Analyzer, Visual Map Explorer &amp; Safe Cleanup Sanctuary</strong></p>

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-disk-space-mcp/">Documentation Site</a> &middot;
  <a href="https://github.com/RIAEvangelist/roshi-disk-space-mcp">GitHub Repository</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.2-d4a853?style=flat-square" alt="Version 0.1.2" />
  <img src="https://img.shields.io/badge/python-%3E%3D3.10-38bdf8?style=flat-square" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/MCP-stdio%20%2B%20REST-34d399?style=flat-square" alt="MCP" />
  <img src="https://img.shields.io/badge/hosts-Hermes%20%7C%20Antigravity%20%7C%20Codex%20%7C%20Claude%20%7C%20VS%20Code-d4a853?style=flat-square" alt="Multi-AI Hosts" />
  <img src="https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-38bdf8?style=flat-square" alt="Platforms" />
  <img src="https://img.shields.io/badge/offline-100%25%20zero--CDN-34d399?style=flat-square" alt="100% Offline" />
  <img src="https://img.shields.io/badge/license-MIT-9fb2c9?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <strong>Directories &amp; Registries:</strong>
  <a href="https://pypi.org/project/roshi-disk-space-mcp/">PyPI</a> &middot;
  <a href="https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.RIAEvangelist/roshi-disk-space-mcp">Official MCP Registry</a> &middot;
  <a href="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-disk-space-mcp">Glama Directory</a> &middot;
  <a href="https://github.com/RIAEvangelist/roshi-disk-space-mcp/releases">GitHub Releases</a>
</p>


<p align="center">
  <a href="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-disk-space-mcp">
    <img width="380" height="200" src="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-disk-space-mcp/badge" alt="Roshi's Disk Space MCP on Glama" />
  </a>
</p>

> **Local-First Notice:** Roshi's Disk Space MCP is designed to be **installed and run 100% locally and offline on your own machine, device, or private server** — never a cloud SaaS. All scanning, SQLite indexing, Canvas/SVG chart rendering, and safe Recycle Bin cleanup run locally with zero external JavaScript CDNs, zero telemetry, and only one Python dependency (`mcp`). Optional Intranet (LAN) hosting is opt-in only and protected by Bearer token authentication.

---

## Highlights

- **Interactive Gravity Well Map (Pure HTML5 Canvas 2D):** Visualizes your heaviest folders and files as celestial mass bodies deforming a subtle spacetime contour grid. Click any golden-ringed folder orb to warp deeper into its gravity well; click any file orb to inspect, reveal in Explorer, or stage for cleanup. Physics settles smoothly and drops to **0% CPU at rest**.
- **Squarified Treemap & Radial Sunburst Views:** Switch instantly between **Gravity Well**, **Squarified Treemap**, and multi-depth **Radial Sunburst** — all rendered 100% offline with zero third-party charting libraries.
- **Local Utilization Charts:** Live mounted drive gauges, file-category donut chart, and file-age histogram ("Dusty Giants" untouched for 6+ months).
- **Smart Bloat Hunter & Lite Duplicate Finder:** Spots reclaimable caches (`node_modules`, `__pycache__`, `.venv`, build outputs, logs, dumps, installers, VM disk images) and finds exact duplicates using an I/O-bounded 2-stage check (size → 16 KB head/tail → SHA-256).
- **Safety-First Cleanup Engine:** Defaults to reversible **OS Recycle Bin / Trash** (pure Win32 `SHFileOperationW` / macOS Trash / Linux FreeDesktop Trash), blocks OS roots and top-level Roshi data vaults, previews every path via `dry_run=True`, logs every cleanup to `~/.roshi-disk-space-mcp/cleanup_audit.jsonl`, and subtracts removed items from cached snapshots live.
- **Resource-Safe Scanning (`gentle` / `balanced` / `max`):** Lowers OS process priority, skips NTFS junctions/symlinks to prevent loops, bounds worker threads, gates on free RAM headroom, and supports instant cancellation.
- **First-Class Multi-AI & Open-Source Support:** Works natively with **Hermes**, **Antigravity**, **Codex**, **Claude Code**, **OpenClaw**, **Cursor**, **VS Code**, and standalone CLI/REST scripts.

---

## Interactive Gravity-Well Storage Observatory

<p align="center">
  <img src="assets/roshi-gravity-well-observatory.png" alt="Roshi at his sanctuary desk observing a holographic sky-cyan and metallic-gold 3D Gravity-Well spacetime mesh pulling heavy folders and caches into balanced harmony" width="100%" />
</p>

## Quick Start

```bash
# Standalone CLI (zero web dependencies)
python run_cli.py volumes
python run_cli.py scan ~ --profile balanced
python run_cli.py bloat
python run_cli.py open-dashboard
```

### MCP Config (Hermes, Antigravity, Codex, Claude Code, VS Code)

```json
{
  "mcpServers": {
    "roshi-disk-space-mcp": {
      "command": "python",
      "args": ["bootstrap_mcp.py"]
    }
  }
}
```

---

## Accessibility & Internationalization (WAI-ARIA 1.2 + 10 Locales)

The documentation site and local status/intranet UI ([`site/app.js`](site/app.js), [`disk_space_mcp/dashboard.py`](disk_space_mcp/dashboard.py), [`disk_space_mcp/hosting.py`](disk_space_mcp/hosting.py), [`disk_space_mcp/lan_share.py`](disk_space_mcp/lan_share.py)) provide accessible, localized interfaces:

- **WAI-ARIA 1.2 & Keyboard Ergonomics:** Semantic landmarks, skip-to-content navigation, accessible labels/status announcements, responsive mobile layouts, and keyboard focus management.
- **10 Languages with RTL Support (`Intl.Locale`):** Browser auto-detection and switcher support for `en`, `es`, `fr`, `de`, `ja`, `zh`, `ko`, `pt`, `ar` (RTL `dir="rtl"`), `hi`.

---

## The Wizard Nexus & Roshi Ecosystem

**Roshi's Disk Space MCP** (`v0.1.2`) is built by **RIAEvangelist (Roshi)** as part of **The Wizard Nexus (TWiN)** local-first storage hygiene and AI operations ecosystem:

- **The Wizard Nexus:** [https://thewizardnexus.com/](https://thewizardnexus.com/) | **Technology & Architecture:** [https://thewizardnexus.com/technology.html](https://thewizardnexus.com/technology.html)
- **Roshi MCP Environment & Storefront:** [https://roshi.thewizardnexus.com/](https://roshi.thewizardnexus.com/)
- **Companion TWiN Platforms:** **Redress** ([https://redress.thewizardnexus.com/](https://redress.thewizardnexus.com/)) | **Sentinel** ([https://sentinel.thewizardnexus.com/](https://sentinel.thewizardnexus.com/)) | **PreCrisis** ([https://precrisis.ai/](https://precrisis.ai/))
- **Documentation Site:** [https://riaevangelist.github.io/roshi-disk-space-mcp/](https://riaevangelist.github.io/roshi-disk-space-mcp/)

## License

MIT License. See [LICENSE](LICENSE). Commercial storefront and ecosystem information: [https://roshi.thewizardnexus.com/](https://roshi.thewizardnexus.com/).
