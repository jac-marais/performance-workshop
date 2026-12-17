#!/usr/bin/env python3
"""Determine whether a workshop consolidation pass has work to do (Step 3 check).

Separates three cases cleanly:
1. Idle period containing only earlier consolidation reports -> skip
2. Active period with new run artifacts or local notes -> run
3. Idle period with a due cached fact (recheck_date <= today) -> run
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any


def check_activity(
    root: Path,
    *,
    since_iso: str,
    today_iso: str | None = None,
) -> dict[str, Any]:
    since_dt = dt.datetime.fromisoformat(since_iso)
    if since_dt.tzinfo is None:
        since_dt = since_dt.replace(tzinfo=dt.timezone.utc)
    today = dt.date.fromisoformat(today_iso) if today_iso else dt.date.today()

    active_items: list[str] = []
    for folder_name in ("runs", "local"):
        folder = root / folder_name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            # Ignore consolidation's own reports, logs, and static privacy/goal files
            if rel.parts[:2] == ("local", "consolidation"):
                continue
            if rel.as_posix() in {"local/privacy-terms.txt", "local/fact-cache.json"}:
                continue
            mtime = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone.utc)
            if mtime > since_dt:
                active_items.append(rel.as_posix())

    due_facts: list[str] = []
    fact_cache = root / "local" / "fact-cache.json"
    if fact_cache.is_file():
        data = json.loads(fact_cache.read_text(encoding="utf-8"))
        for entry in data.get("facts", []):
            recheck = entry.get("recheck_date")
            if recheck and dt.date.fromisoformat(recheck) <= today:
                due_facts.append(str(entry.get("id", "unnamed")))

    should_run = bool(active_items or due_facts)
    return {
        "should_run": should_run,
        "active_items": active_items,
        "due_facts": due_facts,
        "reason": (
            "active_work"
            if active_items
            else ("due_fact_recheck" if due_facts else "idle_skip")
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--since", required=True, help="ISO timestamp of last consolidation pass")
    parser.add_argument("--today", default=None, help="ISO date YYYY-MM-DD (defaults to today)")
    args = parser.parse_args()
    result = check_activity(args.root, since_iso=args.since, today_iso=args.today)
    print(json.dumps(result, indent=2))
    return 0 if result["should_run"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
