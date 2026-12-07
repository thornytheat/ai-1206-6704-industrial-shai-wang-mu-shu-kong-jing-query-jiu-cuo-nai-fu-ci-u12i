"""SQLite WAL receipt archive and atomic JSON exporter."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sieve_mesh_query.core.mesh_wal_store import MeshWalStore, atomic_write_json
from sieve_mesh_query.sieve_receipt_box.contracts import (
    ReceiptArchiveError,
    ReceiptExportReport,
    SieveBlockReceipt,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_receipt_id(query_id: str, raw_query: str, config_hash: str, timestamp_iso: str) -> str:
    """Compute deterministic content-addressed receipt identifier."""
    seed = f"{query_id}|{raw_query}|{config_hash}|{timestamp_iso}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return f"RCPT-{digest.upper()}"


def row_to_receipt(row: Any) -> SieveBlockReceipt:
    return SieveBlockReceipt(
        receipt_id=str(row["receipt_id"]),
        query_id=str(row["query_id"]),
        raw_query=str(row["raw_query"]),
        config_hash=str(row["config_hash"]),
        vocab_version=int(row["vocab_version"]),
        status=str(row["status"]),
        block_codes=tuple(json.loads(str(row["block_codes_json"]))),
        rewrite_tree=json.loads(str(row["rewrite_tree_json"])),
        calibration=json.loads(str(row["calibration_json"])),
        created_at_utc=str(row["created_at_utc"]),
    )


class ReceiptArchiveRepository:
    """WAL-backed archive storing rewrite trees and substitution block receipts."""

    def __init__(self, store: MeshWalStore) -> None:
        self.store = store

    def save_receipt(
        self,
        query_id: str,
        raw_query: str,
        config_hash: str,
        vocab_version: int,
        status: str,
        block_codes: tuple[str, ...],
        rewrite_tree: dict[str, Any],
        calibration: dict[str, Any],
    ) -> SieveBlockReceipt:
        if not query_id.strip():
            raise ReceiptArchiveError("EMPTY_QUERY_ID", "query_id cannot be blank")
        if not config_hash.strip():
            raise ReceiptArchiveError("EMPTY_CONFIG_HASH", "config_hash cannot be blank")
        now = _utc_now_iso()
        receipt_id = make_receipt_id(query_id, raw_query, config_hash, now)
        with self.store.immediate_tx() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO sieve_receipts (
                    receipt_id, query_id, raw_query, config_hash, vocab_version,
                    status, block_codes_json, rewrite_tree_json, calibration_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt_id,
                    query_id,
                    raw_query,
                    config_hash,
                    vocab_version,
                    status,
                    json.dumps(list(block_codes), ensure_ascii=False),
                    json.dumps(rewrite_tree, ensure_ascii=False, sort_keys=True),
                    json.dumps(calibration, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM sieve_receipts WHERE receipt_id = ?", (receipt_id,)).fetchone()
            return row_to_receipt(row)

    def fetch_receipts(
        self,
        config_hash: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[SieveBlockReceipt]:
        if limit < 1:
            raise ReceiptArchiveError("INVALID_LIMIT", "limit must be >= 1")
        clauses: list[str] = []
        params: list[Any] = []
        if config_hash:
            clauses.append("config_hash = ?")
            params.append(config_hash)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM sieve_receipts {where_sql} ORDER BY created_at_utc DESC, receipt_id DESC LIMIT ?"
        params.append(limit)
        with self.store.immediate_tx() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [row_to_receipt(r) for r in rows]

    def export_json(
        self,
        target_path: Path,
        receipts: list[SieveBlockReceipt],
        active_config_hash: str,
    ) -> ReceiptExportReport:
        payload = {
            "active_config_hash": active_config_hash,
            "exported_at_utc": _utc_now_iso(),
            "count": len(receipts),
            "receipts": [r.as_dict() for r in receipts],
        }
        write_res = atomic_write_json(target_path, payload)
        return ReceiptExportReport(
            exported_count=len(receipts),
            active_config_hash=active_config_hash,
            persisted=bool(write_res["persisted"]),
            fallback_mode=str(write_res["fallback_mode"]),
            target_path=str(write_res["target_path"]),
            error_code=write_res.get("error_code"),
            detail=write_res.get("detail"),
        )
