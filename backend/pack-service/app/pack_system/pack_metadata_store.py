from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class PackMetadataStore:
    """SQLite-backed pack metadata index with automatic one-time migration from pack_index.json."""

    def __init__(self, index_path: Path) -> None:
        self.index_path = index_path
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = self.index_path.with_suffix(".sqlite3")
        self._initialize()
        self._migrate_from_json_if_empty()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _initialize(self) -> None:
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS pack_index (
                    pack_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    grade INTEGER,
                    subject TEXT,
                    chapter TEXT,
                    language TEXT,
                    record_json TEXT NOT NULL,
                    PRIMARY KEY (pack_id, version)
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pack_index_grade ON pack_index(grade);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pack_index_subject ON pack_index(subject);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_pack_index_language ON pack_index(language);")

    def _migrate_from_json_if_empty(self) -> None:
        if not self.index_path.exists():
            return
        with self._get_connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM pack_index").fetchone()
            if row and int(row["cnt"]) > 0:
                return
            try:
                records = json.loads(self.index_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            if not isinstance(records, list):
                return
            for record in records:
                if isinstance(record, dict) and record.get("pack_id"):
                    self._upsert_conn(conn, record)

    def _upsert_conn(self, conn: sqlite3.Connection, record: dict[str, Any]) -> None:
        pack_id = str(record.get("pack_id"))
        version = str(record.get("version") or "1.0.0")
        grade = record.get("grade")
        try:
            grade = int(grade) if grade is not None else None
        except (TypeError, ValueError):
            grade = None
        conn.execute(
            """
            INSERT INTO pack_index (pack_id, version, grade, subject, chapter, language, record_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pack_id, version) DO UPDATE SET
                grade = excluded.grade,
                subject = excluded.subject,
                chapter = excluded.chapter,
                language = excluded.language,
                record_json = excluded.record_json;
            """,
            (
                pack_id,
                version,
                grade,
                record.get("subject"),
                record.get("chapter"),
                record.get("language"),
                json.dumps(record, sort_keys=True),
            ),
        )

    def list(self, limit: int | None = None, offset: int = 0) -> list[dict[str, Any]]:
        query = "SELECT record_json FROM pack_index ORDER BY grade, subject, chapter, pack_id, version"
        params: list[Any] = []
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, max(0, offset)])
        with self._get_connection() as conn:
            rows = conn.execute(query, params).fetchall()
            return [json.loads(r["record_json"]) for r in rows]

    def count(self) -> int:
        with self._get_connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM pack_index").fetchone()
            return int(row["cnt"]) if row else 0

    def get(self, pack_id: str, version: str | None = None) -> dict[str, Any] | None:
        with self._get_connection() as conn:
            if version is not None:
                row = conn.execute(
                    "SELECT record_json FROM pack_index WHERE pack_id = ? AND version = ?",
                    (pack_id, version),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT record_json FROM pack_index WHERE pack_id = ? ORDER BY version DESC LIMIT 1",
                    (pack_id,),
                ).fetchone()
            return json.loads(row["record_json"]) if row else None

    def upsert(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._get_connection() as conn:
            self._upsert_conn(conn, record)
            return record

    def remove(self, pack_id: str, version: str | None = None) -> None:
        with self._get_connection() as conn:
            if version is not None:
                conn.execute("DELETE FROM pack_index WHERE pack_id = ? AND version = ?", (pack_id, version))
            else:
                conn.execute("DELETE FROM pack_index WHERE pack_id = ?", (pack_id,))
