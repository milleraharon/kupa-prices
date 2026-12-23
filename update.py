"""Refresh the price lists of all branches. A list that fails a check is not replaced.

  python update.py --previous <folder of the last data> --out <folder for the new data> [--accept <branch id>]

--accept skips the comparison with the previous list for one branch, after a person looked at it.
The script always ends normally. What happened to each branch is written in status.json.
"""
from __future__ import annotations

import argparse
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fetch_prices as fp
import history

ROOT = Path(__file__).resolve().parent
MAX_SHRINK = 0.30  # A list that lost more than this share of its products is refused.
MAX_CHANGED = 0.30  # So is a list where more than this share of the prices changed at once.
RETRY_SECONDS = 20
DOWNLOAD_SECONDS = 150  # For all the files of one branch, so a slow site cannot hold back the others.


class Refused(Exception):
    """The new list looks wrong, so the previous one stays."""


def compare(new: dict, old: dict | None, accept: bool = False) -> bool:
    """True when the new list should replace the old one, False when there is nothing newer. Raises Refused."""
    keys = ("sourceFile", "promosFile")
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y%m%d%H%M%S")
    if any(fp.file_stamp(new[key]) > tomorrow for key in keys):
        raise Refused("the file has a future date")
    if old is None:
        return True
    ages = [(fp.file_stamp(new[key]), fp.file_stamp(old[key])) for key in keys]
    if not accept and any(n < o for n, o in ages):
        raise Refused("the file is older than the current list")
    if all(n == o for n, o in ages) and new == old:
        return False
    if not accept:
        before, after = old["items"], new["items"]
        if len(after) < len(before) * (1 - MAX_SHRINK):
            raise Refused(f"products dropped from {len(before)} to {len(after)}")
        common = before.keys() & after.keys()
        changed = sum(before[c][1] != after[c][1] for c in common)
        if not common or changed > len(common) * MAX_CHANGED:
            raise Refused(f"{changed} of {len(common)} prices changed at once")
    return True


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def within(seconds: float, download, branch: dict):
    """Run the download, but give up after this many seconds in all. A socket timeout only limits each wait."""
    box = {}

    def work() -> None:
        try:
            box["files"] = download(branch)
        except Exception as err:
            box["error"] = err

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError(f"the download took more than {seconds} seconds")
    if "error" in box:
        raise box["error"]
    return box["files"]


def refresh(branch: dict, previous: Path, out: Path, accept: bool, download=fp.download) -> dict:
    """Write out/<id>.json, new or previous, and return the status of the branch."""
    name = f"{branch['id']}.json"
    old = read_json(previous / name)
    result, message = "failed", ""
    for attempt in range(2):
        try:
            new = fp.build(branch, within(DOWNLOAD_SECONDS, download, branch))
            replace = compare(new, old, accept)
            result = "updated" if replace else "unchanged"
            message = ""
            break
        except Refused as err:
            result, message = "refused", str(err)
            break
        except Exception as err:  # Network, broken file, changed format: the previous list stays.
            message = f"{type(err).__name__}: {err}"[:300]
            if attempt == 0:
                time.sleep(RETRY_SECONDS)
    if result == "updated":
        (out / name).write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    elif old is not None:
        shutil.copyfile(previous / name, out / name)
    current = new if result == "updated" else old
    return {
        "result": result, "message": message,
        "published": (current or {}).get("published", ""), "promosPublished": (current or {}).get("promosPublished", ""),
        "items": len((current or {}).get("items", {})), "promos": len((current or {}).get("promos", [])),
    }


def keep_history(branch_id: str, result: str, previous: Path, out: Path, now=None) -> str:
    """Write out/history/<id>.json. Never stops the update of the prices. Returns a message when something is wrong."""
    source, target = previous / "history" / f"{branch_id}.json", out / "history" / f"{branch_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = json.loads(source.read_text(encoding="utf-8")) if source.exists() else None
        if result in ("updated", "unchanged"):
            data = json.loads((out / f"{branch_id}.json").read_text(encoding="utf-8"))
            new = history.update(old, data, now or history.israel_now())
            target.write_text(json.dumps(new, separators=(",", ":")), encoding="utf-8")
            return ""
        message = ""
    except Exception as err:
        message = f"history: {type(err).__name__}: {err}"[:300]
    # Nothing new, or a problem: the previous history goes on as it is.
    if source.exists():
        shutil.copyfile(source, target)
    return message


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--previous", type=Path, required=True)
    args.add_argument("--out", type=Path, required=True)
    args.add_argument("--accept", default="")
    opts = args.parse_args()
    branches = json.loads((ROOT / "stores.json").read_text(encoding="utf-8"))
    opts.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda b: refresh(b, opts.previous, opts.out, b["id"] == opts.accept), branches))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status = {"runAt": now, "branches": {}}
    last = (read_json(opts.previous / "status.json") or {}).get("branches", {})
    for branch, res in zip(branches, results):
        ok = res["result"] in ("updated", "unchanged")
        res["history"] = keep_history(branch["id"], res["result"], opts.previous, opts.out) or "ok"
        res["lastOk"] = now if ok else last.get(branch["id"], {}).get("lastOk", "")
        status["branches"][branch["id"]] = res
        print(branch["id"], res)
    (opts.out / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
