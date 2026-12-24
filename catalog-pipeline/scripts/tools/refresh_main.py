"""Refresh public source declarations and recheck older chapter proofs on Main."""
import json
import os
import time

import partial_sources
from collect_missing import publish_if_idle
from fill_main import main, read, validate, write
from partial_verified import cache, candidate, renewals


def run():
    db = read(main)
    focus = {r[0] for r in db.execute("SELECT manga_id FROM titles")}
    active = {r[0] for r in db.execute("SELECT chapter_id FROM chapters")}
    db.close()
    if not focus:
        raise RuntimeError("Main has no titles to refresh")
    status = dict(pid=os.getpid(), phase="metadata", total=0, attempted=0, passed=0, held=0)

    def progress():
        write(partial_sources.out / "renew_status.json", dict(status, updated=time.time()))

    progress()
    meta = partial_sources.run(focus)
    latest = {}
    for path in (cache, renewals):
        if path.exists():
            for line in path.read_text(encoding="utf8").splitlines():
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                cid = record["cid"]
                if cid in active:
                    latest[cid] = max(latest.get(cid, 0), record["at"])
    db = read(partial_sources.out / "catalog_master.db")
    rows = [r for r in db.execute(partial_sources.query) if r["chapter_id"] in latest
            and time.time() - latest[r["chapter_id"]] > 12 * 3600]
    status.update(phase="checking", total=len(rows))
    progress()
    for row in rows:
        item = candidate(db, meta, row)
        if item:
            result = validate((row, item[0], item[1]))
            if "error" not in result:
                with renewals.open("a", encoding="utf8") as stream:
                    print(json.dumps(result), file=stream)
                status["passed"] += 1
        status["attempted"] += 1
        status["held"] = status["attempted"] - status["passed"]
        progress()
    db.close()
    publish_if_idle()
    status["phase"] = "finished"
    progress()


if __name__ == "__main__":
    import msvcrt

    with (partial_sources.out / "refresh_main.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        run()
