"""Automated unit & integration tests for Roshi's Disk Space MCP."""

from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path

import pytest

from disk_space_mcp.cleanup import check_path_safety, cleanup_paths
from disk_space_mcp.dashboard import DiskSpaceDashboardServer
from disk_space_mcp.hosting import get_hosting_info, set_hosting_mode
from disk_space_mcp.resources import compute_resource_budget, get_memory_snapshot
from disk_space_mcp.scanner import ScanManager, find_duplicate_files, list_volumes
from disk_space_mcp.store import ScanStore


@pytest.fixture()
def sample_tree(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    (root / "media").mkdir(parents=True)
    (root / "project" / "node_modules" / "pkg").mkdir(parents=True)
    (root / "logs").mkdir(parents=True)
    (root / "dups").mkdir(parents=True)

    (root / "media" / "movie.mp4").write_bytes(b"V" * (120 * 1024))
    (root / "media" / "stale.dmp").write_bytes(b"D" * (30 * 1024))
    (root / "project" / "node_modules" / "pkg" / "bundle.js").write_bytes(b"J" * (80 * 1024))
    (root / "logs" / "crash.log").write_bytes(b"L" * (40 * 1024))

    # Exact duplicate files
    dup_payload = b"DUPLICATE_CONTENT_" * 4000
    (root / "dups" / "copy_a.bin").write_bytes(dup_payload)
    (root / "dups" / "copy_b.bin").write_bytes(dup_payload)

    # Make one old dusty file
    old_file = root / "media" / "old_archive.zip"
    old_file.write_bytes(b"Z" * (60 * 1024))
    old_ts = time.time() - (400 * 86400)
    os.utime(old_file, (old_ts, old_ts))
    return root


def test_list_volumes_and_resources() -> None:
    vols = list_volumes()
    assert len(vols) >= 1
    assert all(v["total_bytes"] > 0 for v in vols)
    b = compute_resource_budget("balanced")
    assert b.worker_threads >= 1
    mem = get_memory_snapshot()
    assert "free_pct" in mem


def test_scan_explore_bloat_duplicates_and_cleanup(tmp_path: Path, sample_tree: Path) -> None:
    store = ScanStore(state_dir=tmp_path / "state")
    mgr = ScanManager(store)

    res = mgr.start_scan(str(sample_tree), resource_profile="gentle", wait=True)
    assert res["status"] == "completed"
    sid = res["scan_id"]
    assert res["file_count"] == 7
    assert res["total_bytes"] > 200_000

    # Explore root
    exp = store.explore_path(sid)
    assert exp["current"]["path"] == str(sample_tree)
    assert len(exp["children"]) == 4
    # Heaviest child should be media (120KB + 60KB = 180KB)
    assert exp["children"][0]["name"] == "media"
    assert exp["children"][0]["gravity_pull"] == 1.0

    # Hierarchy tree for sunburst
    tree = store.get_hierarchy_tree(sid, max_depth=3)
    assert tree["name"] == "workspace"
    assert len(tree["children"]) == 4

    # Bloat hotspots (low min_size_mb for test fixture)
    bloat = store.find_bloat_hotspots(sid, min_size_mb=0.01)
    names = {h["name"].lower() for h in bloat["hotspots"]}
    assert "node_modules" in names
    assert "logs" in names
    assert "stale.dmp" in names

    # Duplicates
    dups = find_duplicate_files(store, sid, min_size_mb=0.01)
    assert dups["group_count"] == 1
    assert dups["groups"][0]["count"] == 2

    # Dry-run cleanup first
    target_del = str(sample_tree / "dups" / "copy_b.bin")
    dry = cleanup_paths([target_del], mode="permanent", dry_run=True, confirm=False, store=store, state_dir=store.state_dir)
    assert dry["status"] == "dry_run"
    assert Path(target_del).exists()

    # Confirmed permanent cleanup of test file
    real = cleanup_paths([target_del], mode="permanent", dry_run=False, confirm=True, store=store, state_dir=store.state_dir)
    assert real["status"] == "completed"
    assert real["removed_count"] == 1
    assert not Path(target_del).exists()

    # Scan snapshot should have decremented automatically
    exp_after = store.explore_path(sid, str(sample_tree / "dups"))
    assert len(exp_after["children"]) == 1


def test_protected_paths_blocked() -> None:
    ok_home, _ = check_path_safety(Path.home())
    assert ok_home is False
    ok_vault, _ = check_path_safety(Path.home() / "RoshiModels")
    assert ok_vault is False


def test_hosting_and_http_dashboard(tmp_path: Path, sample_tree: Path) -> None:
    state_dir = tmp_path / "state"
    info = get_hosting_info(state_dir=state_dir)
    assert info["mode"] == "local_only"
    assert info["canonical_url"] == "https://roshi.disk.local/"

    lan = set_hosting_mode("intranet", state_dir=state_dir)
    assert lan["mode"] == "intranet"
    assert lan["token_configured"] is True
    assert "..." in lan["token_preview"]

    back = set_hosting_mode("local_only", state_dir=state_dir)
    assert back["mode"] == "local_only"

    store = ScanStore(state_dir=state_dir)
    mgr = ScanManager(store)
    scan = mgr.start_scan(str(sample_tree), wait=True)

    srv = DiskSpaceDashboardServer(host="127.0.0.1", port=18796, store=store, scanner=mgr)
    srv.start(blocking=False)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:18796/api/v1/health", timeout=2.0) as r:
            health = json.loads(r.read().decode("utf-8"))
            assert health["status"] == "ok"
            assert health["local_hostname"] == "roshi.disk.local"

        with opener.open("http://127.0.0.1:18796/", timeout=2.0) as r:
            html_body = r.read().decode("utf-8")
            assert "Gravity Well" in html_body
            assert "mokugyo.png" in html_body
            assert "https://" not in html_body.split("cdn")[0] or "cdn." not in html_body.lower()

        with opener.open(f"http://127.0.0.1:18796/api/v1/scans/{scan['scan_id']}/explore", timeout=2.0) as r:
            exp = json.loads(r.read().decode("utf-8"))
            assert exp["current"]["name"] == "workspace"
    finally:
        srv.stop()


def test_pause_resume_and_crash_recovery(tmp_path: Path, sample_tree: Path) -> None:
    """Verify SQLite checkpointed pause/resume survives a full process close/restart without duplicate files."""
    state_dir = tmp_path / "state_resume"
    store1 = ScanStore(state_dir=state_dir)

    # Simulate an interrupted scan left mid-flight when the app/daemon closed:
    # root + 1 immediate subdir ('media') already discovered, remaining subdirs still in pending_dirs queue
    scan_id = "scan_crash_sim_01"
    store1.create_scan_record(
        scan_id=scan_id,
        root_path=str(sample_tree),
        resource_profile="balanced",
        max_depth=0,
    )
    media_dir = sample_tree / "media"
    project_dir = sample_tree / "project"
    logs_dir = sample_tree / "logs"
    dups_dir = sample_tree / "dups"
    store1.save_scan_checkpoint(
        scan_id=scan_id,
        batch_rows=[
            (scan_id, 1, None, str(sample_tree), str(sample_tree).lower(), "workspace", 1, 0, 0, 0, 0, "", "other", 0.0, 0),
            (scan_id, 2, 1, str(media_dir), str(media_dir).lower(), "media", 1, 0, 0, 0, 0, "", "other", 0.0, 1),
            (scan_id, 3, 1, str(project_dir), str(project_dir).lower(), "project", 1, 0, 0, 0, 0, "", "other", 0.0, 1),
            (scan_id, 4, 1, str(logs_dir), str(logs_dir).lower(), "logs", 1, 0, 0, 0, 0, "", "other", 0.0, 1),
            (scan_id, 5, 1, str(dups_dir), str(dups_dir).lower(), "dups", 1, 0, 0, 0, 0, "", "other", 0.0, 1),
        ],
        status="running",  # simulates abrupt close while running!
        next_node_id=6,
        include_hidden=True,
        files_scanned=0,
        dirs_scanned=4,
        bytes_scanned=0,
        inaccessible_count=0,
        elapsed_seconds=1.25,
        current_path=str(media_dir),
        cat_totals={},
        pending_dirs=[
            [2, str(media_dir), 1],
            [3, str(project_dir), 1],
            [4, str(logs_dir), 1],
            [5, str(dups_dir), 1],
        ],
    )

    # New Store + ScanManager instance simulates app/daemon reopening after close
    store2 = ScanStore(state_dir=state_dir)
    mgr2 = ScanManager(store2)
    status = mgr2.get_status()
    resumable_ids = [s["scan_id"] for s in status["resumable_scans"]]
    assert scan_id in resumable_ids
    resumable_item = next(s for s in status["resumable_scans"] if s["scan_id"] == scan_id)
    assert resumable_item["status"] == "paused"
    assert resumable_item["pending_dirs_count"] == 4

    # Change speed profile while paused (balanced -> max) and verify it persists on resume
    prof_upd = mgr2.set_scan_profile(scan_id, "max")
    assert prof_upd["updated"] is True
    assert prof_upd["resource_profile"] == "max"
    assert store2.get_scan(scan_id)["resource_profile"] == "max"

    # Resume and verify exact completion + checkpoint cleanup
    completed = mgr2.resume_scan(scan_id, wait=True)
    assert completed["status"] == "completed"
    assert completed["resource_profile"] == "max"
    assert completed["file_count"] == 7
    assert completed["total_bytes"] > 200_000
    assert store2.load_scan_checkpoint(scan_id) is None
    assert mgr2.get_status()["resumable_scans"] == []


def test_dynamic_base_reconciliation_frozen_finalizing_and_zero_io_dups(tmp_path: Path, sample_tree: Path) -> None:
    from disk_space_mcp.scanner import LiveScanState

    store = ScanStore(state_dir=tmp_path / "state")
    mgr = ScanManager(store)

    # First completed scan creates baseline for sample_tree
    first = mgr.start_scan(str(sample_tree), resource_profile="gentle", wait=True)
    assert first["status"] == "completed"
    sid = first["scan_id"]

    # Zero-disk-I/O metadata duplicate finder
    dups = find_duplicate_files(store, sid, min_size_mb=0.01)
    assert dups["method"] == "snapshot_metadata"
    assert dups["disk_reads"] == 0
    assert dups["group_count"] == 1
    assert dups["groups"][0]["count"] == 2

    # Baseline seeding on rescan of same root
    seeds = mgr._seed_expectations(str(sample_tree), is_vol_root=False, vol_used=0)
    assert seeds["has_baseline"] is True
    assert seeds["baseline_files"] == first["file_count"]
    assert seeds["baseline_bytes"] == first["total_bytes"]

    # Dynamic expected base updates upward when reality exceeds prior baseline while dirs remain queued
    budget = compute_resource_budget("balanced")
    live = LiveScanState(
        scan_id="scan_test_dyn",
        root_path=str(sample_tree),
        resource_profile="balanced",
        max_depth=0,
        budget=budget,
        files_scanned=first["file_count"] + 50,
        dirs_scanned=10,
        bytes_scanned=first["total_bytes"] + 500_000,
        pending_dirs_count=4,
        **seeds,
    )
    snap = live.to_dict()
    assert snap["base_adjusted"] is True
    assert snap["expected_files"] > first["file_count"]
    assert snap["expected_bytes"] > first["total_bytes"]
    assert 0.0 < snap["progress_pct"] <= 99.5

    # Walk throughput freezes cleanly upon entering finalizing and does not decay
    live.freeze_walk_metrics()
    live.status = "finalizing"
    live.finalize_phase = "save_dirs"
    live.finalize_done = 5
    live.finalize_total = 10
    fin1 = live.to_dict()
    time.sleep(0.08)
    fin2 = live.to_dict()
    assert fin1["files_per_second"] == fin2["files_per_second"]
    assert fin1["walk_elapsed_seconds"] == fin2["walk_elapsed_seconds"]
    assert fin1["walk_progress_pct"] == 100.0
    assert 60.0 <= fin1["finalize_pct"] <= 70.0

    # Refreshing an MCP ScanManager with cleanup_interrupted=False must NOT pause another process's active scan
    store.create_scan_record(scan_id="scan_ext_running", root_path=str(sample_tree), resource_profile="balanced", max_depth=0)
    store.save_scan_checkpoint(
        scan_id="scan_ext_running",
        batch_rows=[],
        status="running",
        next_node_id=2,
        include_hidden=True,
        files_scanned=1,
        dirs_scanned=1,
        bytes_scanned=100,
        inaccessible_count=0,
        elapsed_seconds=0.5,
        current_path=str(sample_tree),
        cat_totals={},
        pending_dirs=[[1, str(sample_tree), 0]],
    )
    _refreshed_mcp = ScanManager(store, cleanup_interrupted=False)
    assert store.get_scan("scan_ext_running")["status"] == "running"


def test_permanent_delete_clears_readonly_git_objects(tmp_path: Path) -> None:
    import stat

    repo_cache = tmp_path / "repo_cache" / "objects" / "00"
    repo_cache.mkdir(parents=True)
    ro_file = repo_cache / "37171651f6f11ee43446e14ae7ad19d51a20ed"
    ro_file.write_bytes(b"git-object-blob" * 512)
    # Mark file read-only just like Git does on Windows
    os.chmod(ro_file, stat.S_IREAD)

    res = cleanup_paths(
        [str(tmp_path / "repo_cache")],
        mode="permanent",
        dry_run=False,
        confirm=True,
        state_dir=tmp_path / "state",
    )
    assert res["status"] == "completed"
    assert res["removed_count"] == 1
    assert not (tmp_path / "repo_cache").exists()
    assert res["rescan_roots"] == [str(tmp_path.resolve())]


def test_post_cleanup_rescan_roots_highest_independent(tmp_path: Path) -> None:
    from disk_space_mcp.cleanup import compute_post_cleanup_rescan_roots

    # Build a tree:
    #   root/alpha/sub_del/leaf.txt   (sub_del AND leaf.txt deleted -> surviving parent is root/alpha)
    #   root/alpha/nested/file.txt    (file.txt deleted -> parent root/alpha/nested is subsumed by root/alpha!)
    #   root/beta/sibling.bin         (sibling.bin deleted -> independent surviving parent root/beta!)
    alpha = tmp_path / "alpha"
    sub_del = alpha / "sub_del"
    nested = alpha / "nested"
    beta = tmp_path / "beta"
    sub_del.mkdir(parents=True)
    nested.mkdir(parents=True)
    beta.mkdir(parents=True)
    (sub_del / "leaf.txt").write_bytes(b"a" * 32)
    (nested / "file.txt").write_bytes(b"b" * 32)
    (beta / "sibling.bin").write_bytes(b"c" * 32)

    # Delete sub_del, nested/file.txt, and beta/sibling.bin together
    res = cleanup_paths(
        [
            str(sub_del),
            str(sub_del / "leaf.txt"),
            str(nested / "file.txt"),
            str(beta / "sibling.bin"),
        ],
        mode="permanent",
        dry_run=False,
        confirm=True,
        state_dir=tmp_path / "state",
    )
    # sub_del was deleted first, so sub_del/leaf.txt is already gone (blocked_count=1 or removed)
    assert res["removed_count"] >= 3
    roots = res["rescan_roots"]
    # Expect ONLY [alpha, beta]:
    # - alpha/nested is subsumed by alpha
    # - sub_del was deleted so its parent alpha is used (never sub_del!)
    # - beta is independent of alpha
    assert set(roots) == {str(alpha.resolve()), str(beta.resolve())}

    # Direct pure helper check when both parent dir and child file are in removed_paths
    direct = compute_post_cleanup_rescan_roots(
        [
            str(sub_del),
            str(sub_del / "leaf.txt"),
            str(nested / "file.txt"),
            str(beta / "sibling.bin"),
        ]
    )
    assert set(direct) == {str(alpha.resolve()), str(beta.resolve())}
