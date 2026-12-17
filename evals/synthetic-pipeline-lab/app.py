#!/usr/bin/env python3
"""Synthetic stateful document-revision pipeline lab (generic, durable SQLite).

Intentionally models classic Tier 0-3 performance anti-patterns:
- Per-record synchronous commits instead of per-batch commits
- Multiple HTTP round trips per record (save revision + read latest + update latest + write audit log)
- O(N^2) cumulative full-document re-serialization on every revision
- Base64-encoded binary inside uncompressed JSON (+33% envelope tax)
- O(history) branch copy cloning every historical revision in one transaction
- Durable SQLite on disk (NOT an in-memory mock)

Runs locally with Python stdlib only.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


def init_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=FULL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS revisions (
            doc_id TEXT NOT NULL,
            rev_id INTEGER NOT NULL,
            envelope_json TEXT NOT NULL,
            PRIMARY KEY (doc_id, rev_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS doc_heads (
            doc_id TEXT PRIMARY KEY,
            latest_rev INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_events (
            doc_id TEXT NOT NULL,
            rev_id INTEGER NOT NULL,
            event_json TEXT NOT NULL,
            PRIMARY KEY (doc_id, rev_id)
        )
        """
    )
    conn.commit()
    return conn


class NaivePipelineServer:
    """Deliberately unoptimized durable HTTP revision store."""

    def __init__(self, db_path: Path) -> None:
        self.conn = init_db(db_path)
        self.lock = threading.RLock()
        self.stats = {
            "http_requests": 0,
            "db_queries": 0,
            "db_commits": 0,
            "wire_bytes": 0,
            "stored_bytes": 0,
        }
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def reset_stats(self) -> None:
        with self.lock:
            for k in self.stats:
                self.stats[k] = 0

    def snapshot_stats(self) -> dict[str, int]:
        with self.lock:
            return dict(self.stats)

    def start(self) -> int:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b"{}"
                with parent.lock:
                    parent.stats["http_requests"] += 1
                    parent.stats["wire_bytes"] += len(raw)
                return json.loads(raw.decode("utf-8"))

            def _send_json(self, code: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                with parent.lock:
                    parent.stats["wire_bytes"] += len(body)
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                body = self._read_json()
                with parent.lock:
                    cur = parent.conn.cursor()
                    if self.path == "/v1/revisions":
                        raw_str = json.dumps(body)
                        cur.execute(
                            "INSERT OR REPLACE INTO revisions(doc_id, rev_id, envelope_json) VALUES (?, ?, ?)",
                            (body["doc_id"], int(body["rev_id"]), raw_str),
                        )
                        parent.conn.commit()
                        parent.stats["db_queries"] += 1
                        parent.stats["db_commits"] += 1
                        parent.stats["stored_bytes"] += len(raw_str)
                        self._send_json(200, {"ok": True})
                        return
                    if self.path == "/v1/latest":
                        cur.execute(
                            "INSERT OR REPLACE INTO doc_heads(doc_id, latest_rev) VALUES (?, ?)",
                            (body["doc_id"], int(body["latest_rev"])),
                        )
                        parent.conn.commit()
                        parent.stats["db_queries"] += 1
                        parent.stats["db_commits"] += 1
                        self._send_json(200, {"ok": True})
                        return
                    if self.path == "/v1/audit":
                        raw_str = json.dumps(body["events"])
                        cur.execute(
                            "INSERT OR REPLACE INTO audit_events(doc_id, rev_id, event_json) VALUES (?, ?, ?)",
                            (body["doc_id"], int(body["rev_id"]), raw_str),
                        )
                        parent.conn.commit()
                        parent.stats["db_queries"] += 1
                        parent.stats["db_commits"] += 1
                        parent.stats["stored_bytes"] += len(raw_str)
                        self._send_json(200, {"ok": True})
                        return
                    if self.path == "/v1/branch":
                        src = body["src_doc"]
                        dst = body["dst_doc"]
                        rows = cur.execute(
                            "SELECT rev_id, envelope_json FROM revisions WHERE doc_id = ? ORDER BY rev_id",
                            (src,),
                        ).fetchall()
                        parent.stats["db_queries"] += 1
                        for rev_id, env in rows:
                            cur.execute(
                                "INSERT OR REPLACE INTO revisions(doc_id, rev_id, envelope_json) VALUES (?, ?, ?)",
                                (dst, rev_id, env),
                            )
                            parent.stats["db_queries"] += 1
                            parent.stats["stored_bytes"] += len(env)
                        head = cur.execute("SELECT latest_rev FROM doc_heads WHERE doc_id = ?", (src,)).fetchone()
                        parent.stats["db_queries"] += 1
                        if head:
                            cur.execute(
                                "INSERT OR REPLACE INTO doc_heads(doc_id, latest_rev) VALUES (?, ?)",
                                (dst, head[0]),
                            )
                            parent.stats["db_queries"] += 1
                        parent.conn.commit()
                        parent.stats["db_commits"] += 1
                        self._send_json(200, {"copied_rows": len(rows)})
                        return
                self._send_json(404, {"error": "not found"})

            def do_GET(self) -> None:  # noqa: N802
                with parent.lock:
                    parent.stats["http_requests"] += 1
                    cur = parent.conn.cursor()
                    if self.path.startswith("/v1/latest/"):
                        did = self.path.split("/v1/latest/", 1)[1]
                        row = cur.execute("SELECT latest_rev FROM doc_heads WHERE doc_id = ?", (did,)).fetchone()
                        parent.stats["db_queries"] += 1
                        self._send_json(200, {"latest_rev": row[0] if row else -1})
                        return
                    if self.path.startswith("/v1/revisions/"):
                        rest = self.path.split("/v1/revisions/", 1)[1]
                        did, rev = rest.split("/", 1)
                        row = cur.execute(
                            "SELECT envelope_json FROM revisions WHERE doc_id = ? AND rev_id = ?",
                            (did, int(rev)),
                        ).fetchone()
                        parent.stats["db_queries"] += 1
                        self._send_json(200, json.loads(row[0]) if row else {})
                        return
                self._send_json(404, {"error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return port

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        self.conn.close()


def _http_post(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get(url: str) -> dict[str, Any]:
    with urllib.request.urlopen(url) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_naive_workload(base_url: str, doc_id: str, *, batches: int = 20, records_per_batch: int = 4) -> dict[str, Any]:
    """Run one multi-batch revision pipeline with naive per-record full-history saves."""
    entries: list[dict[str, Any]] = []
    rev_num = 0
    for batch_idx in range(batches):
        for rec_idx in range(records_per_batch):
            rev_num += 1
            entries.append(
                {
                    "batch": batch_idx,
                    "record": rec_idx,
                    "stage": "transform" if rec_idx % 2 else "ingest",
                    "body": f"record-{batch_idx}-{rec_idx}-" + ("sample_field_value_" * 20),
                }
            )
            # Anti-pattern 1: base64 inside JSON of the entire growing document on every record.
            raw_doc = json.dumps({"entries": entries, "revision": rev_num}).encode("utf-8")
            b64_doc = base64.b64encode(raw_doc).decode("ascii")
            # Anti-pattern 2: 4 sequential HTTP calls per record (save revision, get latest, set latest, log audit).
            _http_post(
                f"{base_url}/v1/revisions",
                {"version": 1, "doc_id": doc_id, "rev_id": rev_num, "payload_b64": b64_doc},
            )
            head = _http_get(f"{base_url}/v1/latest/{doc_id}")
            if rev_num > head["latest_rev"]:
                _http_post(f"{base_url}/v1/latest", {"doc_id": doc_id, "latest_rev": rev_num})
            _http_post(
                f"{base_url}/v1/audit",
                {"doc_id": doc_id, "rev_id": rev_num, "events": [{"op": "append", "rev": rev_num}]},
            )

    # Branch document at end and read back final state from the branched copy.
    branch_id = f"{doc_id}-branch"
    _http_post(f"{base_url}/v1/branch", {"src_doc": doc_id, "dst_doc": branch_id})
    branch_head = _http_get(f"{base_url}/v1/latest/{branch_id}")
    env = _http_get(f"{base_url}/v1/revisions/{branch_id}/{branch_head['latest_rev']}")
    restored = json.loads(base64.b64decode(env["payload_b64"]).decode("utf-8"))
    return {
        "doc_id": doc_id,
        "latest_rev": branch_head["latest_rev"],
        "entry_count": len(restored["entries"]),
        "last_body": restored["entries"][-1]["body"],
        "revision": restored["revision"],
    }


if __name__ == "__main__":
    tmp = Path("/tmp/perf_lab_demo.db")
    if tmp.exists():
        tmp.unlink()
    srv = NaivePipelineServer(tmp)
    port = srv.start()
    try:
        t0 = time.perf_counter()
        out = run_naive_workload(f"http://127.0.0.1:{port}", "doc-1", batches=10, records_per_batch=3)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        print(json.dumps({"elapsed_ms": round(dt_ms, 2), "output": out, "stats": srv.snapshot_stats()}, indent=2))
    finally:
        srv.stop()
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{tmp}{suffix}")
            if p.exists():
                p.unlink()
