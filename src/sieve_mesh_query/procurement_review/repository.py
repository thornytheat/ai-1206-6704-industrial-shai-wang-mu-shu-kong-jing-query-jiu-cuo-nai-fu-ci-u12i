"""SQLite WAL persistence for sticky procurement verdicts and idempotent reviews."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from sieve_mesh_query.core.mesh_wal_store import MeshWalStore
from sieve_mesh_query.procurement_review.contracts import ProcurementVerdict


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ProcurementStateRepository:
    """Owns receipt procurement state rows and idempotent review records."""

    def __init__(self, store: MeshWalStore) -> None:
        self.store = store
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self.store.immediate_tx() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS receipt_procurement_state (
                    receipt_id TEXT PRIMARY KEY,
                    procurement_state TEXT NOT NULL,
                    usable_for_procurement INTEGER NOT NULL,
                    reason_codes_json TEXT NOT NULL,
                    verdict_json TEXT NOT NULL,
                    origin_vocab_version INTEGER,
                    origin_config_hash TEXT,
                    impact_vocab_version INTEGER,
                    impact_config_hash TEXT,
                    manual_review_id TEXT,
                    updated_at_utc TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS procurement_reviews (
                    review_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    receipt_id TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    note TEXT NOT NULL,
                    verdict_json TEXT NOT NULL,
                    attempt_no INTEGER NOT NULL DEFAULT 1,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_procurement_reviews_receipt "
                "ON procurement_reviews(receipt_id, created_at_utc)"
            )

    def upsert_verdict(self, verdict: ProcurementVerdict) -> None:
        now = _utc_now_iso()
        payload = json.dumps(verdict.as_dict(), ensure_ascii=False, sort_keys=True)
        with self.store.immediate_tx() as conn:
            conn.execute(
                """
                INSERT INTO receipt_procurement_state (
                    receipt_id, procurement_state, usable_for_procurement, reason_codes_json,
                    verdict_json, origin_vocab_version, origin_config_hash,
                    impact_vocab_version, impact_config_hash, manual_review_id, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(receipt_id) DO UPDATE SET
                    procurement_state = excluded.procurement_state,
                    usable_for_procurement = excluded.usable_for_procurement,
                    reason_codes_json = excluded.reason_codes_json,
                    verdict_json = excluded.verdict_json,
                    origin_vocab_version = excluded.origin_vocab_version,
                    origin_config_hash = excluded.origin_config_hash,
                    impact_vocab_version = excluded.impact_vocab_version,
                    impact_config_hash = excluded.impact_config_hash,
                    manual_review_id = excluded.manual_review_id,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    verdict.receipt_id,
                    verdict.procurement_state,
                    1 if verdict.usable_for_procurement else 0,
                    json.dumps(list(verdict.reason_codes), ensure_ascii=False),
                    payload,
                    verdict.origin_vocab_version,
                    verdict.origin_config_hash,
                    verdict.adjudicated_vocab_version,
                    verdict.adjudicated_config_hash,
                    verdict.review_id,
                    now,
                ),
            )

    def get_state_row(self, receipt_id: str) -> dict[str, Any] | None:
        with self.store.immediate_tx() as conn:
            row = conn.execute(
                "SELECT * FROM receipt_procurement_state WHERE receipt_id = ?", (receipt_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def get_verdict(self, receipt_id: str) -> ProcurementVerdict | None:
        row = self.get_state_row(receipt_id)
        if row is None:
            return None
        return ProcurementVerdict.from_dict(json.loads(str(row["verdict_json"])))

    def states_for(self, receipt_ids: list[str] | tuple[str, ...]) -> dict[str, ProcurementVerdict]:
        if not receipt_ids:
            return {}
        placeholders = ",".join("?" for _ in receipt_ids)
        with self.store.immediate_tx() as conn:
            rows = conn.execute(
                f"SELECT * FROM receipt_procurement_state WHERE receipt_id IN ({placeholders})",
                tuple(receipt_ids),
            ).fetchall()
        return {
            str(row["receipt_id"]): ProcurementVerdict.from_dict(json.loads(str(row["verdict_json"])))
            for row in rows
        }

    def summarize_states(self) -> dict[str, int]:
        with self.store.immediate_tx() as conn:
            rows = conn.execute(
                "SELECT procurement_state, COUNT(*) AS n FROM receipt_procurement_state GROUP BY procurement_state"
            ).fetchall()
            return {str(row["procurement_state"]): int(row["n"]) for row in rows}

    def insert_review(
        self,
        review_id: str,
        idempotency_key: str,
        receipt_id: str,
        decision: str,
        reviewer: str,
        note: str,
        verdict: ProcurementVerdict,
    ) -> dict[str, Any]:
        now = _utc_now_iso()
        with self.store.immediate_tx() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO procurement_reviews (
                        review_id, idempotency_key, receipt_id, decision, reviewer, note,
                        verdict_json, attempt_no, created_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        review_id,
                        idempotency_key,
                        receipt_id,
                        decision,
                        reviewer,
                        note,
                        json.dumps(verdict.as_dict(), ensure_ascii=False, sort_keys=True),
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError:
                existing = conn.execute(
                    "SELECT * FROM procurement_reviews WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
                if existing is None:
                    raise
                return dict(existing)
            row = conn.execute(
                "SELECT * FROM procurement_reviews WHERE review_id = ?", (review_id,)
            ).fetchone()
            return dict(row)

    def get_review_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        with self.store.immediate_tx() as conn:
            row = conn.execute(
                "SELECT * FROM procurement_reviews WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            return dict(row) if row is not None else None

    def get_review(self, review_id: str) -> dict[str, Any] | None:
        with self.store.immediate_tx() as conn:
            row = conn.execute(
                "SELECT * FROM procurement_reviews WHERE review_id = ?", (review_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def list_reviews(self, receipt_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        with self.store.immediate_tx() as conn:
            if receipt_id:
                rows = conn.execute(
                    "SELECT * FROM procurement_reviews WHERE receipt_id = ? "
                    "ORDER BY created_at_utc DESC, review_id DESC LIMIT ?",
                    (receipt_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM procurement_reviews ORDER BY created_at_utc DESC, review_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
