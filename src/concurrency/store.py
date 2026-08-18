"""SQLite store for offline concurrency-analysis facts.

The database is intentionally target-local: FM-Agent writes it under the
target project's ``fm_agent/`` directory and treats it as derived analysis
state, separate from codegraph's own SQLite database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 2

_SOURCE_LOC_RE = re.compile(
    r'\{\s*"ln"\s*:\s*(?P<line>\d+)\s*,\s*"cl"\s*:\s*(?P<column>\d+)'
    r'\s*,\s*"fl"\s*:\s*"(?P<file>[^"]+)"\s*\}'
)


def _connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(db_path: str | Path) -> None:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS schema_info (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS analysis_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                backend TEXT NOT NULL,
                input_path TEXT NOT NULL,
                created_at TEXT NOT NULL,
                bitcode_json TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                summary_extra_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS memory_accesses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('load', 'store', 'unknown')),
                stmt_hash TEXT NOT NULL,
                stmt TEXT NOT NULL,
                source_loc TEXT NOT NULL DEFAULT '',
                file TEXT,
                line INTEGER,
                column INTEGER,
                function_name TEXT,
                UNIQUE (run_id, kind, stmt_hash, source_loc)
            );

            CREATE TABLE IF NOT EXISTS access_pairs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
                store_access_id INTEGER NOT NULL REFERENCES memory_accesses(id) ON DELETE CASCADE,
                load_access_id INTEGER NOT NULL REFERENCES memory_accesses(id) ON DELETE CASCADE,
                mhp INTEGER NOT NULL,
                alias INTEGER NOT NULL,
                protected_by_common_lock INTEGER NOT NULL,
                raw_json TEXT NOT NULL,
                pair_hash TEXT NOT NULL,
                UNIQUE (run_id, pair_hash)
            );

            CREATE TABLE IF NOT EXISTS thread_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
                creator TEXT NOT NULL,
                thread_entry TEXT NOT NULL,
                via TEXT NOT NULL,
                source_loc TEXT NOT NULL DEFAULT '',
                file TEXT,
                line INTEGER,
                column INTEGER,
                fork_site_icfg_node_id INTEGER,
                indirect INTEGER NOT NULL,
                raw_json TEXT NOT NULL,
                edge_hash TEXT NOT NULL,
                UNIQUE (run_id, edge_hash)
            );

            CREATE INDEX IF NOT EXISTS idx_memory_accesses_loc
                ON memory_accesses(file, line, column);
            CREATE INDEX IF NOT EXISTS idx_memory_accesses_run_kind
                ON memory_accesses(run_id, kind);
            CREATE INDEX IF NOT EXISTS idx_access_pairs_run
                ON access_pairs(run_id);
            CREATE INDEX IF NOT EXISTS idx_access_pairs_store
                ON access_pairs(store_access_id);
            CREATE INDEX IF NOT EXISTS idx_access_pairs_load
                ON access_pairs(load_access_id);
            CREATE INDEX IF NOT EXISTS idx_thread_edges_run
                ON thread_edges(run_id);
            CREATE INDEX IF NOT EXISTS idx_thread_edges_entry
                ON thread_edges(thread_entry);
            """
        )
        conn.execute(
            """
            INSERT INTO schema_info(key, value)
            VALUES ('schema_version', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(SCHEMA_VERSION),),
        )


def _stable_hash(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8", errors="replace"))
        digest.update(b"\0")
    return digest.hexdigest()


def _parse_source_loc(source_loc: str) -> tuple[str | None, int | None, int | None]:
    if not source_loc:
        return None, None, None
    match = _SOURCE_LOC_RE.search(source_loc)
    if not match:
        return None, None, None
    return (
        match.group("file"),
        int(match.group("line")),
        int(match.group("column")),
    )


def _insert_access(conn: sqlite3.Connection, run_id: int, access: dict[str, Any]) -> int:
    kind = access.get("kind") or "unknown"
    stmt = access.get("stmt") or ""
    source_loc = access.get("source_loc") or ""
    file, line, column = _parse_source_loc(source_loc)
    function_name = access.get("function")
    stmt_hash = _stable_hash(stmt)

    conn.execute(
        """
        INSERT OR IGNORE INTO memory_accesses(
            run_id, kind, stmt_hash, stmt, source_loc, file, line, column, function_name
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (run_id, kind, stmt_hash, stmt, source_loc, file, line, column, function_name),
    )
    row = conn.execute(
        """
        SELECT id
        FROM memory_accesses
        WHERE run_id = ? AND kind = ? AND stmt_hash = ? AND source_loc = ?
        """,
        (run_id, kind, stmt_hash, source_loc),
    ).fetchone()
    if row is None:
        raise RuntimeError("failed to insert memory access")
    return int(row["id"])


def import_svf_json(db_path: str | Path, json_path: str | Path) -> dict[str, int]:
    """Import one ``fm-svf-mhp`` JSON result into ``db_path``."""

    payload = json.loads(Path(json_path).read_text())
    bitcode = payload.get("bitcode")
    summary = payload.get("summary") or {}
    summary_extra = payload.get("summary_extra") or {}
    candidates = payload.get("race_candidates") or []
    thread_edges = payload.get("thread_edges") or []

    init_db(db_path)
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO analysis_runs(
                backend, input_path, created_at, bitcode_json, summary_json, summary_extra_json
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "svf_mhp",
                str(json_path),
                datetime.now(timezone.utc).isoformat(),
                json.dumps(bitcode, ensure_ascii=False, sort_keys=True),
                json.dumps(summary, ensure_ascii=False, sort_keys=True),
                json.dumps(summary_extra, ensure_ascii=False, sort_keys=True),
            ),
        )
        run_id = int(cur.lastrowid)

        thread_edge_count = 0
        for edge in thread_edges:
            source_loc = edge.get("source_loc") or ""
            file, line, column = _parse_source_loc(source_loc)
            raw_json = json.dumps(edge, ensure_ascii=False, sort_keys=True)
            edge_hash = _stable_hash(raw_json)
            conn.execute(
                """
                INSERT OR IGNORE INTO thread_edges(
                    run_id, creator, thread_entry, via, source_loc, file, line,
                    column, fork_site_icfg_node_id, indirect, raw_json, edge_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    edge.get("creator") or "",
                    edge.get("thread_entry") or "",
                    edge.get("via") or "",
                    source_loc,
                    file,
                    line,
                    column,
                    edge.get("fork_site_icfg_node_id"),
                    int(bool(edge.get("indirect"))),
                    raw_json,
                    edge_hash,
                ),
            )
            thread_edge_count += 1

        pair_count = 0
        for candidate in candidates:
            store_id = _insert_access(conn, run_id, candidate.get("store") or {})
            load_id = _insert_access(conn, run_id, candidate.get("load") or {})
            pair_hash = _stable_hash(str(store_id), str(load_id), json.dumps(candidate, sort_keys=True))
            conn.execute(
                """
                INSERT OR IGNORE INTO access_pairs(
                    run_id, store_access_id, load_access_id, mhp, alias,
                    protected_by_common_lock, raw_json, pair_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    store_id,
                    load_id,
                    int(bool(candidate.get("mhp"))),
                    int(bool(candidate.get("alias"))),
                    int(bool(candidate.get("protected_by_common_lock"))),
                    json.dumps(candidate, ensure_ascii=False, sort_keys=True),
                    pair_hash,
                ),
            )
            pair_count += 1

        access_count = conn.execute(
            "SELECT COUNT(*) AS n FROM memory_accesses WHERE run_id = ?", (run_id,)
        ).fetchone()["n"]

    return {
        "run_id": run_id,
        "candidate_count": pair_count,
        "access_count": int(access_count),
        "thread_edge_count": thread_edge_count,
    }


def summarize_db(db_path: str | Path) -> dict[str, Any]:
    with _connect(db_path) as conn:
        runs = conn.execute("SELECT COUNT(*) AS n FROM analysis_runs").fetchone()["n"]
        pairs = conn.execute("SELECT COUNT(*) AS n FROM access_pairs").fetchone()["n"]
        accesses = conn.execute("SELECT COUNT(*) AS n FROM memory_accesses").fetchone()["n"]
        thread_edges = conn.execute("SELECT COUNT(*) AS n FROM thread_edges").fetchone()["n"]
        top_files = conn.execute(
            """
            SELECT file, COUNT(*) AS n
            FROM memory_accesses
            WHERE file IS NOT NULL
            GROUP BY file
            ORDER BY n DESC, file ASC
            LIMIT 10
            """
        ).fetchall()
    return {
        "runs": int(runs),
        "access_pairs": int(pairs),
        "memory_accesses": int(accesses),
        "thread_edges": int(thread_edges),
        "top_files": [{"file": row["file"], "accesses": int(row["n"])} for row in top_files],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Import/query FM-Agent concurrency facts")
    sub = parser.add_subparsers(dest="cmd", required=True)

    init_parser = sub.add_parser("init", help="Initialize a concurrency SQLite database")
    init_parser.add_argument("db")

    import_parser = sub.add_parser("import-svf", help="Import fm-svf-mhp JSON")
    import_parser.add_argument("json")
    import_parser.add_argument("--db", required=True)

    summary_parser = sub.add_parser("summary", help="Summarize a concurrency database")
    summary_parser.add_argument("db")

    args = parser.parse_args()
    if args.cmd == "init":
        init_db(args.db)
        print(json.dumps({"ok": True, "db": args.db}, indent=2, ensure_ascii=False))
    elif args.cmd == "import-svf":
        result = import_svf_json(args.db, args.json)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.cmd == "summary":
        print(json.dumps(summarize_db(args.db), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
