---
name: roshi-disk-space-mcp
description: >-
  100% offline, ultra-lite disk space analyzer, Gravity-Well / Treemap / Sunburst visual map
  explorer, Bloat Hunter, duplicate detector, and safe Recycle Bin cleanup dashboard
  (`https://roshi.disk.local/`). Use when analyzing disk usage, finding large or stale files,
  detecting caches/bloat/duplicates, exploring folder buildup, or safely reclaiming storage.
---

# Roshi's Disk Space MCP

Use **Roshi's Disk Space MCP** (`https://roshi.disk.local/`) whenever the user wants to inspect drive utilization, explore where files are piling up, visualize storage with the interactive **Gravity Well / Treemap / Sunburst** dashboard, hunt down caches/duplicates/dusty giants, or safely reclaim disk space.

## Recommended Workflow

1. **Check drives first**: Call `list_volumes()` to show live total/used/free capacity and health tier across all mounted drives.
2. **Run a resource-safe scan**: Call `scan_disk(path=..., resource_profile="balanced", wait=False)` (or `wait=True` for targeted folders). Monitor with `get_scan_status(scan_id=...)` or cancel cleanly via `cancel_scan(scan_id=...)`.
3. **Explore & diagnose**:
   - `explore_directory(scan_id=..., path=...)` for breadcrumbs, children sorted by size, gravity-well pull scores, and category breakdown.
   - `get_heavy_items(scan_id=..., stale_days=180)` for largest files, top folders, dusty giants, and age histogram.
   - `find_bloat_hotspots(scan_id=..., min_size_mb=20)` for `node_modules`, `__pycache__`, `.venv`, build/dist, logs, crash dumps, installers, and disk images.
   - `find_duplicate_files(scan_id=..., min_size_mb=5)` for I/O-bounded exact SHA-256 duplicate groups.
4. **Open the Gravity Well Dashboard**: Call `open_dashboard()` to open the native chromeless desktop app at `https://roshi.disk.local/` (100% offline — zero external CDNs).
5. **Clean safely**: Always preview via `cleanup_paths(paths=[...], mode="recycle_bin", dry_run=True)` first, confirm with the user, and only then execute with `dry_run=False, confirm=True`.
