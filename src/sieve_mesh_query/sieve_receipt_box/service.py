"""Public facade for archiving and querying config-hash-bound sieve block receipts."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from sieve_mesh_query.core.mesh_wal_store import MeshWalStore
from sieve_mesh_query.corrode_policy_gate.contracts import PolicyDecision
from sieve_mesh_query.mesh_vocab_vault.service import MeshVocabVaultService
from sieve_mesh_query.sieve_prob_cal.contracts import CalibrationOutcome
from sieve_mesh_query.sieve_receipt_box.contracts import (
    ReceiptExportReport,
    SieveBlockReceipt,
)
from sieve_mesh_query.sieve_receipt_box.receipt_archive import ReceiptArchiveRepository
from sieve_mesh_query.wire_alias_dag.contracts import RewriteTreeResult


class SieveReceiptBoxService:
    """Manages persistent block receipts with config_hash-invalidated query views."""

    def __init__(
        self,
        store: MeshWalStore,
        vault: MeshVocabVaultService | None = None,
    ) -> None:
        self._repo = ReceiptArchiveRepository(store=store)
        self._vault = vault
        self._lock = threading.RLock()
        self._cached_hash: str | None = None
        self._cached_active_receipts: list[SieveBlockReceipt] | None = None
        self._invalidation_count: int = 0

    def on_config_invalidated(self, config_hash: str, version: int) -> None:
        """Invalidate cached active-edition receipt view upon vocab publish/rollback."""
        with self._lock:
            if self._cached_hash != config_hash:
                self._cached_hash = None
                self._cached_active_receipts = None
                self._invalidation_count += 1

    def cache_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cached_hash": self._cached_hash,
                "cached_count": 0 if self._cached_active_receipts is None else len(self._cached_active_receipts),
                "invalidation_count": self._invalidation_count,
            }

    def archive_evaluation(
        self,
        query_id: str,
        raw_query: str,
        rewrite_tree: RewriteTreeResult,
        policy_decision: PolicyDecision,
        calibration: CalibrationOutcome,
        vocab_version: int,
        config_hash: str,
        evaluation_context: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> SieveBlockReceipt:
        block_codes: list[str] = []
        if calibration.is_ood:
            block_codes.append("OOD_QUERY_REJECTED")
        if not policy_decision.allowed:
            block_codes.append(f"POLICY_{policy_decision.action}:{policy_decision.winning_rule_id}")
        for slip in rewrite_tree.blocked_slips:
            if slip.scope == "REQUESTED_SUBSTITUTE":
                block_codes.append(f"{slip.block_code}:{slip.src}->{slip.dst}")
        if policy_decision.overlap_conflicts:
            block_codes.append("WINDOW_OVERLAP_CONFLICT")

        has_requested_block = any(s.scope == "REQUESTED_SUBSTITUTE" for s in rewrite_tree.blocked_slips)
        status = "BLOCKED" if (calibration.is_ood or not policy_decision.allowed or has_requested_block) else "NORMALIZED"

        saved = self._repo.save_receipt(
            query_id=query_id,
            raw_query=raw_query,
            config_hash=config_hash,
            vocab_version=vocab_version,
            status=status,
            block_codes=tuple(dict.fromkeys(block_codes)),
            rewrite_tree=rewrite_tree.as_dict(),
            calibration=calibration.as_dict(),
            policy_decision=policy_decision.as_dict(),
            evaluation_context=evaluation_context,
            idempotency_key=idempotency_key,
        )
        with self._lock:
            self._cached_active_receipts = None
        return saved

    def list_receipts(
        self,
        active_only: bool = False,
        status: str | None = None,
        limit: int = 100,
    ) -> tuple[list[SieveBlockReceipt], bool]:
        if active_only and self._vault is not None:
            active_hash = self._vault.current_config_hash()
            with self._lock:
                if (
                    self._cached_hash == active_hash
                    and self._cached_active_receipts is not None
                    and status is None
                ):
                    return list(self._cached_active_receipts[:limit]), True
            rows = self._repo.fetch_receipts(config_hash=active_hash, status=status, limit=limit)
            if status is None:
                with self._lock:
                    self._cached_hash = active_hash
                    self._cached_active_receipts = list(rows)
            return rows, False
        rows = self._repo.fetch_receipts(config_hash=None, status=status, limit=limit)
        return rows, False

    def export_receipts(
        self,
        target_path: Path,
        active_only: bool = False,
        limit: int = 200,
    ) -> ReceiptExportReport:
        active_hash = self._vault.current_config_hash() if self._vault is not None else "standalone"
        receipts, _ = self.list_receipts(active_only=active_only, limit=limit)
        return self._repo.export_json(target_path=target_path, receipts=receipts, active_config_hash=active_hash)

    def export_rows(
        self,
        target_path: Path,
        receipts: list[SieveBlockReceipt],
        active_config_hash: str,
        procurement_by_id: dict[str, dict[str, Any]] | None = None,
        procurement_summary: dict[str, Any] | None = None,
    ) -> ReceiptExportReport:
        """Atomically export an explicit receipt page with procurement verdicts overlaid."""
        return self._repo.export_json(
            target_path=target_path,
            receipts=receipts,
            active_config_hash=active_config_hash,
            procurement_by_id=procurement_by_id,
            procurement_summary=procurement_summary,
        )

    def receipt_count(self) -> int:
        return self._repo.count_receipts()
