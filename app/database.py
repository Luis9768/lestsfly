"""SQLite (WAL mode) persistence layer for opportunities, resumes, and applications."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thread-safe SQLite repository wrapper using WAL mode and a serialized write lock."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self.init_db()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=20.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS opportunities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_hash TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    company_or_org TEXT NOT NULL,
                    location TEXT NOT NULL,
                    modality TEXT NOT NULL,
                    salary_text TEXT NOT NULL,
                    is_bank INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL,
                    description TEXT NOT NULL,
                    match_score INTEGER NOT NULL DEFAULT 0,
                    matching_skills_json TEXT NOT NULL DEFAULT '[]',
                    missing_skills_json TEXT NOT NULL DEFAULT '[]',
                    raw_url TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'NEW',
                    extra_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_opp_status ON opportunities(status);
                CREATE INDEX IF NOT EXISTS idx_opp_kind ON opportunities(kind);
                CREATE INDEX IF NOT EXISTS idx_opp_score ON opportunities(match_score DESC);

                CREATE TABLE IF NOT EXISTS resume_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
                    mode TEXT NOT NULL,
                    pdf_path TEXT NOT NULL,
                    docx_path TEXT NOT NULL,
                    tailored_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
                    platform TEXT NOT NULL,
                    apply_mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    ics_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    collected_count INTEGER NOT NULL DEFAULT 0,
                    new_count INTEGER NOT NULL DEFAULT 0,
                    notified_count INTEGER NOT NULL DEFAULT 0,
                    errors_json TEXT NOT NULL DEFAULT '[]'
                );
                """
            )

            columns = {row["name"] for row in conn.execute("PRAGMA table_info(opportunities)")}
            for name, definition in (
                ("stage", "TEXT NOT NULL DEFAULT ''"),
                ("documents_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("duplicate_of", "INTEGER"),
            ):
                if name not in columns:
                    conn.execute(f"ALTER TABLE opportunities ADD COLUMN {name} {definition}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opp_duplicate ON opportunities(duplicate_of)")

    def get_state(self, key: str) -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else ""

    def set_state(self, key: str, value: str) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES (?, ?)", (key, value))

    def set_stage(self, opp_id: int, stage: str) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute(
                "UPDATE opportunities SET stage = ?, updated_at = ? WHERE id = ?", (stage, _utc_now(), opp_id)
            )

    def add_document(self, opp_id: int, kind: str, path: str) -> None:
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT documents_json FROM opportunities WHERE id = ?", (opp_id,)).fetchone()
            documents = {**json.loads(row["documents_json"]), kind: path}
            conn.execute(
                "UPDATE opportunities SET documents_json = ? WHERE id = ?",
                (json.dumps(documents, ensure_ascii=False), opp_id),
            )

    def mark_duplicate(self, opp_id: int, original_id: int) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute(
                "UPDATE opportunities SET status = 'DUPLICATE', duplicate_of = ?, updated_at = ? WHERE id = ?",
                (original_id, _utc_now(), opp_id),
            )

    def upsert_opportunity(self, record: dict[str, Any]) -> tuple[int, bool]:
        """Insert a new opportunity or skip on dedup_hash or matching URL. Returns (id, is_new)."""
        now = _utc_now()
        with self._write_lock, self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM opportunities WHERE dedup_hash = ? OR (raw_url != '' AND raw_url = ?)",
                (record["dedup_hash"], record["raw_url"]),
            ).fetchone()
            if existing:
                return int(existing["id"]), False

            cur = conn.execute(
                """
                INSERT INTO opportunities (
                    dedup_hash, source, external_id, kind, category, title,
                    company_or_org, location, modality, salary_text, is_bank,
                    summary, description, match_score, matching_skills_json,
                    missing_skills_json, raw_url, status, extra_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["dedup_hash"],
                    record["source"],
                    record["external_id"],
                    record["kind"],
                    record["category"],
                    record["title"],
                    record["company_or_org"],
                    record["location"],
                    record["modality"],
                    record["salary_text"],
                    1 if record.get("is_bank") else 0,
                    record["summary"],
                    record["description"],
                    int(record.get("match_score", 0)),
                    json.dumps(record.get("matching_skills", []), ensure_ascii=False),
                    json.dumps(record.get("missing_skills", []), ensure_ascii=False),
                    record["raw_url"],
                    record.get("status", "NEW"),
                    json.dumps(record.get("extra", {}), ensure_ascii=False),
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid), True

    def _hydrate(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["is_bank"] = bool(item["is_bank"])
        item["matching_skills"] = json.loads(item.pop("matching_skills_json", "[]"))
        item["missing_skills"] = json.loads(item.pop("missing_skills_json", "[]"))
        item["extra"] = json.loads(item.pop("extra_json", "{}"))
        item["documents"] = json.loads(item.pop("documents_json", "{}"))
        return item

    @staticmethod
    def _also_on(conn: sqlite3.Connection, opp_id: int) -> list[dict[str, str]]:
        rows = conn.execute("SELECT source, raw_url FROM opportunities WHERE duplicate_of = ?", (opp_id,))
        return [dict(row) for row in rows]

    def get_opportunity(self, opp_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM opportunities WHERE id = ?", (opp_id,)).fetchone()
            if not row:
                return None
            opp = self._hydrate(row)
            opp["also_on"] = self._also_on(conn, opp_id)
            opp["resumes"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, mode, pdf_path, docx_path, created_at FROM resume_versions WHERE opportunity_id = ? ORDER BY id DESC",
                    (opp_id,),
                ).fetchall()
            ]
            opp["applications"] = [
                dict(a)
                for a in conn.execute(
                    "SELECT id, platform, apply_mode, status, notes, ics_path, created_at FROM applications WHERE opportunity_id = ? ORDER BY id DESC",
                    (opp_id,),
                ).fetchall()
            ]
            return opp

    def list_opportunities(
        self,
        status: str | None = None,
        kind: str | None = None,
        only_banks: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if only_banks:
            clauses.append("is_bank = 1")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM opportunities
            {where_sql}
            ORDER BY is_bank DESC, match_score DESC, id DESC
            LIMIT ?
        """
        params.append(limit)

        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [self._hydrate(row) for row in rows]
            for item in items:
                item["also_on"] = self._also_on(conn, item["id"])
                item["resumes"] = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, mode, pdf_path, docx_path FROM resume_versions WHERE opportunity_id = ? ORDER BY id DESC",
                        (item["id"],),
                    ).fetchall()
                ]
                item["applications"] = [
                    dict(a)
                    for a in conn.execute(
                        "SELECT id, platform, apply_mode, status, notes, ics_path FROM applications WHERE opportunity_id = ? ORDER BY id DESC LIMIT 1",
                        (item["id"],),
                    ).fetchall()
                ]
            return items

    def update_status(self, opp_id: int, status: str, expected: str | None = None) -> bool:
        """Change the status. With `expected`, only if nobody (e.g. the user) changed it meanwhile."""
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                "UPDATE opportunities SET status = ?, updated_at = ? WHERE id = ? AND status = COALESCE(?, status)",
                (status, _utc_now(), opp_id, expected),
            )
            if status == "APPLIED":
                conn.execute("UPDATE opportunities SET stage = 'enviada' WHERE id = ? AND stage = ''", (opp_id,))
            return cur.rowcount > 0

    def update_evaluation(self, opp_id: int, scored: dict[str, Any], status: str, expected: str) -> bool:
        """Store a fresh classification, unless the status changed since it was read."""
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE opportunities SET category = ?, is_bank = ?, summary = ?, match_score = ?,
                    matching_skills_json = ?, missing_skills_json = ?, extra_json = ?, status = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    scored["category"],
                    1 if scored["is_bank"] else 0,
                    scored["summary"],
                    scored["match_score"],
                    json.dumps(scored["matching_skills"], ensure_ascii=False),
                    json.dumps(scored["missing_skills"], ensure_ascii=False),
                    json.dumps(scored["extra"], ensure_ascii=False),
                    status,
                    _utc_now(),
                    opp_id,
                    expected,
                ),
            )
            return cur.rowcount > 0

    def save_resume_version(
        self,
        opportunity_id: int,
        mode: str,
        pdf_path: str,
        docx_path: str,
        tailored_data: dict[str, Any],
    ) -> int:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO resume_versions (opportunity_id, mode, pdf_path, docx_path, tailored_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    opportunity_id,
                    mode,
                    pdf_path,
                    docx_path,
                    json.dumps(tailored_data, ensure_ascii=False),
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def log_application(
        self,
        opportunity_id: int,
        platform: str,
        apply_mode: str,
        status: str,
        notes: str = "",
        ics_path: str = "",
    ) -> int:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO applications (opportunity_id, platform, apply_mode, status, notes, ics_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (opportunity_id, platform, apply_mode, status, notes, ics_path, _utc_now()),
            )
            return int(cur.lastrowid)

    def log_run(
        self,
        started_at: str,
        finished_at: str,
        collected_count: int,
        new_count: int,
        notified_count: int,
        errors: list[str],
    ) -> int:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO run_logs (started_at, finished_at, collected_count, new_count, notified_count, errors_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    started_at,
                    finished_at,
                    collected_count,
                    new_count,
                    notified_count,
                    json.dumps(errors, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def get_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]
            banks = conn.execute("SELECT COUNT(*) FROM opportunities WHERE is_bank = 1").fetchone()[0]
            concursos = conn.execute(
                "SELECT COUNT(*) FROM opportunities WHERE kind = 'concurso'"
            ).fetchone()[0]
            by_status = {
                row["status"]: row["cnt"]
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM opportunities GROUP BY status"
                ).fetchall()
            }
            last_run = conn.execute(
                "SELECT * FROM run_logs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return {
                "total": total,
                "banks": banks,
                "concursos": concursos,
                "by_status": by_status,
                "last_run": dict(last_run) if last_run else None,
            }
