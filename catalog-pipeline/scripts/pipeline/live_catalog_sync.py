#!/usr/bin/env python3
"""
LIVE CONTINUOUS CATALOG INTEGRATOR (v1.0)
Watches running crawler SQLite WAL databases (kuroiru_master.db, mangadot.db, aniworks.db)
without blocking or locking them. Whenever new data arrives, it automatically runs:
  1) rebuild_unified_catalog.py  (hot backup snapshots -> atomic zero-mixing catalog_master.db)
  2) enrich_catalog_v2.py        (franchises, subparts, volumes, canonical totals, strict tiers)
  3) export_anihosts_bundle.py   (fresh JSONL + publish_ready + franchises + manifest.json)
Writes live heartbeat status to: UNIFIED_MANGA_CATALOG/_live_sync_status.json
"""

import argparse
import json
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

SCRATCH = config.DATA_DIR
SCRIPTS_DIR = config.PIPELINE_DIR
CATALOG_DIR = config.OUTPUT_DIR
STATUS_FILE = config.STATUS_FILE

WATCH_DBS = [
    SCRATCH / "kuroiru_master.db",
    SCRATCH / "mangadot.db",
    SCRATCH / "mangadot_chapters.db",
    SCRATCH / "mangadex_images_patch.db",
    SCRATCH / "mangadex_chapters_patch.db",
    SCRATCH / "aniworks.db",
    SCRATCH / "webtoons.db",
    SCRATCH / "animeplanet.db",
    SCRATCH / "atsu.db",
]


def db_sig(path: Path):
    parts = []
    for cand in (path, path.with_name(path.name + "-wal")):
        if cand.exists():
            try:
                st = cand.stat()
                parts.append((st.st_size, st.st_mtime_ns))
            except OSError:
                parts.append((0, 0))
        else:
            parts.append((0, 0))
    return tuple(parts)


def all_sigs():
    return {p.name: db_sig(p) for p in WATCH_DBS}


def write_status(state: dict):
    CATALOG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_FILE.with_name(STATUS_FILE.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATUS_FILE)


def run_step(cmd: list[str], label: str, state: dict) -> bool:
    state["phase"] = label
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    write_status(state)
    print(f"[sync] >>> {label}")
    t0 = time.monotonic()
    res = subprocess.run(cmd, cwd=str(SCRIPTS_DIR), text=True, errors="replace")
    dt = round(time.monotonic() - t0, 1)
    if res.returncode != 0:
        print(f"[sync] !!! {label} FAILED (exit {res.returncode}, {dt}s)")
        state["last_error"] = f"{label} exited with code {res.returncode}"
        return False
    print(f"[sync] <<< {label} OK ({dt}s)")
    return True


def main():
    p = argparse.ArgumentParser(description="Continuous live catalog integrator")
    p.add_argument("--interval", type=int, default=300, help="Seconds between checks/syncs (default 300)")
    p.add_argument("--once", action="store_true", help="Run one sync cycle and exit")
    p.add_argument("--skip-initial", action="store_true", help="Wait for first DB change before syncing")
    p.add_argument("--with-live-match", action="store_true", help="Also call live anihosts-manga-api matcher each cycle")
    args = p.parse_args()

    stop = {"flag": False}

    def handle_stop(_s, _f):
        stop["flag"] = True
        print("\n[sync] Gracefully stopping after current step...")

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    py = sys.executable
    state = {
        "active": True,
        "cycle": 0,
        "interval_s": args.interval,
        "phase": "idle",
        "last_success_at": None,
        "last_duration_s": None,
        "last_error": None,
        "next_check_at": None,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    last_sigs = all_sigs() if args.skip_initial else {}
    write_status(state)

    while not stop["flag"]:
        cur_sigs = all_sigs()
        if cur_sigs != last_sigs or args.once:
            state["cycle"] += 1
            t_cycle = time.monotonic()
            state["last_error"] = None
            state["next_check_at"] = None
            changed = [k for k, v in cur_sigs.items() if last_sigs.get(k) != v]
            print(f"\n[sync] === Cycle #{state['cycle']} triggered by: {changed or ['manual']} ===")

            ok1 = run_step([py, "-u", str(SCRIPTS_DIR / "rebuild_unified_catalog.py")], "rebuild_unified_catalog_and_v2", state)
            exp_cmd = [py, "-u", str(SCRIPTS_DIR / "export_anihosts_bundle.py")]
            if not args.with_live_match:
                exp_cmd.append("--skip-live-match")
            ok3 = ok1 and run_step(exp_cmd, "export_anihosts_bundle", state)

            if ok3:
                last_sigs = all_sigs()
                state["last_success_at"] = datetime.now(timezone.utc).isoformat()
                state["last_duration_s"] = round(time.monotonic() - t_cycle, 1)
                state["phase"] = "idle"
                print(f"[sync] === Cycle #{state['cycle']} COMPLETE in {state['last_duration_s']}s ===")
            else:
                state["phase"] = "error"
        else:
            state["phase"] = "idle"
            print(f"[sync] No DB changes detected; skipping rebuild.")

        if args.once:
            break

        next_ts = time.time() + args.interval
        state["next_check_at"] = datetime.fromtimestamp(next_ts, tz=timezone.utc).isoformat()
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        write_status(state)

        while not stop["flag"] and time.time() < next_ts:
            time.sleep(min(2.0, max(0.1, next_ts - time.time())))

    state["active"] = False
    state["phase"] = "stopped"
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    write_status(state)
    print("[sync] Stopped.")


if __name__ == "__main__":
    main()
