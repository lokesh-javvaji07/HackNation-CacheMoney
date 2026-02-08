from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from threading import Lock

from .types import KnowledgeDocument

SCHEMA_VERSION = "1"

EVENT_COLUMNS = [
    "event_id",
    "request_id",
    "status",
    "created_at_utc",
    "reason",
    "question_text",
    "conversation_id",
    "ticket_number",
    "module",
    "category",
    "answer_type_hint",
    "proposed_kb_article_id",
    "draft_title",
    "draft_body",
    "draft_summary",
    "resolution",
    "conversation_summary",
    "top_references_json",
    "reviewed_by",
    "reviewed_at_utc",
    "review_notes",
    "published_kb_article_id",
    "published_by",
    "published_at_utc",
    "publish_notes",
]


class LearningStore:
    def __init__(self, db_path: str) -> None:
        self.db_path = str(Path(db_path))
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA temp_store=MEMORY")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.executescript(
                    """
                    PRAGMA journal_mode=WAL;
                    CREATE TABLE IF NOT EXISTS schema_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS learning_events (
                        event_id TEXT PRIMARY KEY,
                        request_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        question_text TEXT NOT NULL,
                        conversation_id TEXT NOT NULL,
                        ticket_number TEXT NOT NULL,
                        module TEXT NOT NULL,
                        category TEXT NOT NULL,
                        answer_type_hint TEXT NOT NULL,
                        proposed_kb_article_id TEXT NOT NULL,
                        draft_title TEXT NOT NULL,
                        draft_body TEXT NOT NULL,
                        draft_summary TEXT NOT NULL,
                        top_references_json TEXT NOT NULL,
                        reviewed_by TEXT NOT NULL,
                        reviewed_at_utc TEXT NOT NULL,
                        review_notes TEXT NOT NULL,
                        published_kb_article_id TEXT NOT NULL,
                        published_by TEXT NOT NULL,
                        published_at_utc TEXT NOT NULL,
                        publish_notes TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS learning_lineage (
                        lineage_id TEXT PRIMARY KEY,
                        event_id TEXT NOT NULL,
                        published_kb_article_id TEXT NOT NULL,
                        source_type TEXT NOT NULL,
                        source_reference_json TEXT NOT NULL,
                        published_at_utc TEXT NOT NULL,
                        published_by TEXT NOT NULL,
                        publish_notes TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS learning_audit (
                        audit_id TEXT PRIMARY KEY,
                        event_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        actor TEXT NOT NULL,
                        details_json TEXT NOT NULL,
                        timestamp_utc TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS published_kb (
                        kb_article_id TEXT PRIMARY KEY,
                        event_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        body TEXT NOT NULL,
                        module TEXT NOT NULL,
                        category TEXT NOT NULL,
                        status TEXT NOT NULL,
                        metadata_json TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_learning_events_status_created
                        ON learning_events(status, created_at_utc DESC);
                    CREATE INDEX IF NOT EXISTS idx_learning_events_created
                        ON learning_events(created_at_utc DESC);
                    CREATE INDEX IF NOT EXISTS idx_learning_lineage_event
                        ON learning_lineage(event_id);
                    CREATE INDEX IF NOT EXISTS idx_learning_lineage_published
                        ON learning_lineage(published_at_utc DESC);
                    CREATE INDEX IF NOT EXISTS idx_learning_audit_event_time
                        ON learning_audit(event_id, timestamp_utc DESC);
                    CREATE INDEX IF NOT EXISTS idx_published_kb_event
                        ON published_kb(event_id);
                    """
                )
                # Migration: add conversation_summary if missing (for existing DBs)
                cur = conn.execute("PRAGMA table_info(learning_events)")
                columns = [row[1] for row in cur.fetchall()]
                if "conversation_summary" not in columns:
                    conn.execute(
                        "ALTER TABLE learning_events ADD COLUMN conversation_summary TEXT NOT NULL DEFAULT ''"
                    )
                if "resolution" not in columns:
                    conn.execute(
                        "ALTER TABLE learning_events ADD COLUMN resolution TEXT NOT NULL DEFAULT ''"
                    )
                conn.execute(
                    """
                    INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (SCHEMA_VERSION,),
                )

    def counts(self) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM learning_events) AS learning_events,
                    (SELECT COUNT(*) FROM learning_lineage) AS lineage_records,
                    (SELECT COUNT(*) FROM learning_audit) AS audit_records,
                    (SELECT COUNT(*) FROM published_kb) AS published_kb
                """
            ).fetchone()
            assert row is not None
            return {
                "learning_events": int(row["learning_events"]),
                "lineage_records": int(row["lineage_records"]),
                "audit_records": int(row["audit_records"]),
                "published_kb": int(row["published_kb"]),
            }

    def schema_version(self) -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
        if row is None:
            return SCHEMA_VERSION
        return str(row["value"])

    def upsert_event(self, event: dict[str, object]) -> None:
        payload = self._event_to_row(event)
        placeholders = ", ".join(["?"] * len(EVENT_COLUMNS))
        assignments = ", ".join(f"{name}=excluded.{name}" for name in EVENT_COLUMNS[1:])
        sql = (
            f"INSERT INTO learning_events ({', '.join(EVENT_COLUMNS)}) VALUES ({placeholders}) "
            f"ON CONFLICT(event_id) DO UPDATE SET {assignments}"
        )
        with self._lock:
            with self._connect() as conn:
                conn.execute(sql, payload)

    def get_event(self, event_id: str) -> dict[str, object] | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {', '.join(EVENT_COLUMNS)} FROM learning_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
        if row is None:
            return None
        return self._event_from_row(row)

    def list_events(
        self,
        status: str | None,
        limit: int,
    ) -> tuple[list[dict[str, object]], int]:
        normalized_status = (status or "").strip()
        where_clause = ""
        where_params: list[object] = []
        if normalized_status:
            where_clause = "WHERE lower(status) = lower(?)"
            where_params.append(normalized_status)

        with self._connect() as conn:
            count_row = conn.execute(
                f"SELECT COUNT(*) AS total FROM learning_events {where_clause}",
                where_params,
            ).fetchone()
            assert count_row is not None
            total = int(count_row["total"])

            rows = conn.execute(
                f"""
                SELECT {', '.join(EVENT_COLUMNS)}
                FROM learning_events
                {where_clause}
                ORDER BY created_at_utc DESC, event_id DESC
                LIMIT ?
                """,
                [*where_params, max(1, min(limit, 500))],
            ).fetchall()

        return [self._event_from_row(row) for row in rows], total

    def insert_lineage(self, record: dict[str, object]) -> None:
        payload = (
            str(record.get("lineage_id", "")),
            str(record.get("event_id", "")),
            str(record.get("published_kb_article_id", "")),
            str(record.get("source_type", "")),
            json.dumps(record.get("source_reference", {}), ensure_ascii=True),
            str(record.get("published_at_utc", "")),
            str(record.get("published_by", "")),
            str(record.get("publish_notes", "")),
        )
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO learning_lineage (
                        lineage_id,
                        event_id,
                        published_kb_article_id,
                        source_type,
                        source_reference_json,
                        published_at_utc,
                        published_by,
                        publish_notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(lineage_id) DO UPDATE SET
                        event_id = excluded.event_id,
                        published_kb_article_id = excluded.published_kb_article_id,
                        source_type = excluded.source_type,
                        source_reference_json = excluded.source_reference_json,
                        published_at_utc = excluded.published_at_utc,
                        published_by = excluded.published_by,
                        publish_notes = excluded.publish_notes
                    """,
                    payload,
                )

    def list_lineage(self, limit: int = 100) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    lineage_id,
                    event_id,
                    published_kb_article_id,
                    source_type,
                    source_reference_json,
                    published_at_utc,
                    published_by,
                    publish_notes
                FROM learning_lineage
                ORDER BY published_at_utc DESC, lineage_id DESC
                LIMIT ?
                """,
                (max(1, min(limit, 1000)),),
            ).fetchall()

        records: list[dict[str, object]] = []
        for row in rows:
            records.append(
                {
                    "lineage_id": row["lineage_id"],
                    "event_id": row["event_id"],
                    "published_kb_article_id": row["published_kb_article_id"],
                    "source_type": row["source_type"],
                    "source_reference": self._safe_json(row["source_reference_json"], {}),
                    "published_at_utc": row["published_at_utc"],
                    "published_by": row["published_by"],
                    "publish_notes": row["publish_notes"],
                }
            )
        return records

    def append_audit(self, entry: dict[str, object]) -> None:
        payload = (
            str(entry.get("audit_id", "")),
            str(entry.get("event_id", "")),
            str(entry.get("action", "")),
            str(entry.get("actor", "")),
            json.dumps(entry.get("details", {}), ensure_ascii=True),
            str(entry.get("timestamp_utc", "")),
        )
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO learning_audit (
                        audit_id,
                        event_id,
                        action,
                        actor,
                        details_json,
                        timestamp_utc
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(audit_id) DO UPDATE SET
                        event_id = excluded.event_id,
                        action = excluded.action,
                        actor = excluded.actor,
                        details_json = excluded.details_json,
                        timestamp_utc = excluded.timestamp_utc
                    """,
                    payload,
                )

    def list_audit(
        self,
        event_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, object]]:
        normalized_event_id = (event_id or "").strip()
        where_clause = ""
        params: list[object] = []
        if normalized_event_id:
            where_clause = "WHERE event_id = ?"
            params.append(normalized_event_id)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    audit_id,
                    event_id,
                    action,
                    actor,
                    details_json,
                    timestamp_utc
                FROM learning_audit
                {where_clause}
                ORDER BY timestamp_utc DESC, audit_id DESC
                LIMIT ?
                """,
                [*params, max(1, min(limit, 1000))],
            ).fetchall()

        output: list[dict[str, object]] = []
        for row in rows:
            output.append(
                {
                    "audit_id": row["audit_id"],
                    "event_id": row["event_id"],
                    "action": row["action"],
                    "actor": row["actor"],
                    "details": self._safe_json(row["details_json"], {}),
                    "timestamp_utc": row["timestamp_utc"],
                }
            )
        return output

    def upsert_published_kb(self, doc: KnowledgeDocument, event_id: str) -> None:
        metadata = dict(doc.metadata or {})
        created_at = str(metadata.get("created_at", ""))
        updated_at = str(metadata.get("updated_at", ""))
        payload = (
            doc.source_id,
            event_id,
            doc.title,
            doc.body,
            doc.module,
            doc.category,
            doc.status,
            json.dumps(metadata, ensure_ascii=True),
            created_at,
            updated_at,
        )
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO published_kb (
                        kb_article_id,
                        event_id,
                        title,
                        body,
                        module,
                        category,
                        status,
                        metadata_json,
                        created_at_utc,
                        updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(kb_article_id) DO UPDATE SET
                        event_id = excluded.event_id,
                        title = excluded.title,
                        body = excluded.body,
                        module = excluded.module,
                        category = excluded.category,
                        status = excluded.status,
                        metadata_json = excluded.metadata_json,
                        created_at_utc = excluded.created_at_utc,
                        updated_at_utc = excluded.updated_at_utc
                    """,
                    payload,
                )

    def list_published_kb_docs(self) -> list[KnowledgeDocument]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    kb_article_id,
                    title,
                    body,
                    module,
                    category,
                    status,
                    metadata_json
                FROM published_kb
                ORDER BY updated_at_utc DESC, kb_article_id DESC
                """
            ).fetchall()

        docs: list[KnowledgeDocument] = []
        for row in rows:
            docs.append(
                KnowledgeDocument(
                    source_id=row["kb_article_id"],
                    source_type="KB",
                    title=row["title"],
                    body=row["body"],
                    module=row["module"],
                    category=row["category"],
                    status=row["status"],
                    metadata=self._safe_json(row["metadata_json"], {}),
                )
            )
        return docs

    @staticmethod
    def _event_to_row(event: dict[str, object]) -> tuple[object, ...]:
        top_references = event.get("top_references", [])
        top_references_json = json.dumps(top_references, ensure_ascii=True)
        values: list[object] = []
        for key in EVENT_COLUMNS:
            if key == "top_references_json":
                values.append(top_references_json)
                continue
            values.append(str(event.get(key, "")))
        return tuple(values)

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> dict[str, object]:
        payload = {key: row[key] for key in EVENT_COLUMNS if key != "top_references_json"}
        payload["top_references"] = LearningStore._safe_json(row["top_references_json"], [])
        return payload

    @staticmethod
    def _safe_json(raw: str, default: object) -> object:
        if not raw:
            return default
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
