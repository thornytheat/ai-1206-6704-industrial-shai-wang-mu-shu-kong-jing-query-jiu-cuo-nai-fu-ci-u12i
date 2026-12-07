"""Public facade: system-adjudicated procurement scope, sticky suspensions, idempotent reviews."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from typing import Any

from sieve_mesh_query.corrode_policy_gate.contracts import AlloyExposureRequest
from sieve_mesh_query.mesh_vocab_vault.service import MeshVocabVaultService
from sieve_mesh_query.sieve_receipt_box.contracts import SieveBlockReceipt
from sieve_mesh_query.sieve_receipt_box.receipt_archive import ReceiptArchiveRepository
from sieve_mesh_query.wire_alias_dag.service import resolve_canonical_alloy_token
from sieve_mesh_query.procurement_review.adjudicator import (
    build_initial_verdict,
    classify_impact,
    diff_corrosion_usage,
    extract_exposure_request,
    is_manual_terminal_state,
    manual_review_verdict,
    replay_policy,
    utc_now_iso,
)
from sieve_mesh_query.procurement_review.contracts import (
    REVIEW_DECISIONS,
    STATE_BLOCKED_NOT_PURCHASABLE,
    STATE_REVIEW_REQUIRED,
    STATE_REVIEW_UPHELD,
    STATE_SUSPENDED_WITHDRAWN_BASIS,
    ProcurementReviewError,
    ProcurementReviewRecord,
    ProcurementVerdict,
    WithdrawalImpactReport,
)
from sieve_mesh_query.procurement_review.repository import ProcurementStateRepository


def _review_id_for_key(idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:16].upper()
    return f"REV-{digest}"


def _derive_review_key(receipt_id: str, decision: str, reviewer: str, note: str, target_version: int | None) -> str:
    seed = f"{receipt_id}|{decision}|{reviewer}|{note}|{target_version}"
    return f"AUTO-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:24].upper()}"


class ProcurementAdjudicationService:
    """Adjudicates which archived correction results remain procurable after vocab withdrawals.

    Invariants enforced here:
    * Impact scope is computed per receipt by replaying its frozen evidence against the
      receipt's own pinned edition and the withdrawing edition -- never a bulk disable.
    * A withdrawal suspension is persisted as sticky state; dictionary rollback never
      clears it automatically.
    * Review retries share an idempotency key and never insert ``sieve_receipts`` rows.
    """

    def __init__(self, store: Any, vault: MeshVocabVaultService) -> None:
        self._store = store
        self._vault = vault
        self._receipts = ReceiptArchiveRepository(store=store)
        self._states = ProcurementStateRepository(store=store)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ views
    def record_archive(self, receipt: SieveBlockReceipt) -> ProcurementVerdict:
        """Persist the archive-time procurement mark for a freshly archived receipt."""
        verdict = build_initial_verdict(receipt)
        self._states.upsert_verdict(verdict)
        return verdict

    def effective_verdicts(self, receipts: list[SieveBlockReceipt]) -> dict[str, ProcurementVerdict]:
        """Return the effective mark for each receipt: persisted adjudication wins over the
        archive-time default, so rollback cannot silently revert a sticky suspension."""
        stored = self._states.states_for([r.receipt_id for r in receipts])
        result: dict[str, ProcurementVerdict] = {}
        for receipt in receipts:
            result[receipt.receipt_id] = stored.get(receipt.receipt_id) or build_initial_verdict(receipt)
        return result

    def get_verdict(self, receipt_id: str) -> ProcurementVerdict | None:
        return self._states.get_verdict(receipt_id)

    def summarize(self) -> dict[str, Any]:
        receipts = self._receipts.fetch_all_receipts()
        verdicts = self.effective_verdicts(receipts)
        state_counts: dict[str, int] = {}
        usable_ids: list[str] = []
        suspended_ids: list[str] = []
        for verdict in verdicts.values():
            state_counts[verdict.procurement_state] = state_counts.get(verdict.procurement_state, 0) + 1
            if verdict.usable_for_procurement:
                usable_ids.append(verdict.receipt_id)
            if verdict.procurement_state == STATE_SUSPENDED_WITHDRAWN_BASIS:
                suspended_ids.append(verdict.receipt_id)
        return {
            "total_receipts": len(receipts),
            "usable_count": len(usable_ids),
            "suspended_count": len(suspended_ids),
            "state_counts": dict(sorted(state_counts.items())),
            "suspended_receipt_ids": sorted(suspended_ids),
        }

    # ------------------------------------------------------------- adjudication
    def adjudicate_receipt(
        self,
        receipt: SieveBlockReceipt,
        candidate_version: int | None = None,
        candidate_edition: Any | None = None,
        persist: bool = False,
    ) -> ProcurementVerdict:
        """Replay one receipt against its origin edition and an adjudicating edition."""
        origin_edition = self._vault.get_edition(receipt.vocab_version)
        if candidate_edition is not None:
            candidate = candidate_edition
        elif candidate_version is not None:
            candidate = self._vault.get_edition(candidate_version)
        else:
            candidate = self._vault.current_edition()

        request = extract_exposure_request(receipt)
        if request is None:
            origin_decision = None
            candidate_decision = None
            changes: tuple[dict[str, Any], ...] = ()
        else:
            # Re-resolve the alloy alias through the receipt's own pinned edition graph
            # so replay judges the same canonical grade the original recall used.
            canonical_alloy = resolve_canonical_alloy_token(
                raw_alloy=request.alloy,
                alloy_grades=origin_edition.payload.get("alloy_grades", {}),
                synonym_edges=origin_edition.payload.get("synonym_edges", []),
            )
            if canonical_alloy != request.alloy:
                request = AlloyExposureRequest(
                    alloy=canonical_alloy,
                    medium=request.medium,
                    eval_timestamp_utc=request.eval_timestamp_utc,
                    temp_c=request.temp_c,
                    chloride_ppm=request.chloride_ppm,
                    ph=request.ph,
                )
            origin_decision = replay_policy(
                origin_edition.payload, request, origin_edition.config_hash
            )
            candidate_decision = replay_policy(
                candidate.payload, request, candidate.config_hash
            )
            changes = diff_corrosion_usage(origin_edition.payload, candidate.payload)

        verdict = classify_impact(
            receipt=receipt,
            origin_edition=origin_edition,
            candidate_edition=candidate,
            origin_decision=origin_decision,
            candidate_decision=candidate_decision,
            changes=changes,
        )
        if persist:
            self._states.upsert_verdict(verdict)
        return verdict

    def run_impact_scan(
        self,
        candidate_version: int | None = None,
        receipt_ids: list[str] | tuple[str, ...] | None = None,
    ) -> WithdrawalImpactReport:
        """Adjudicate the exact disable scope of a dictionary withdrawal across receipts."""
        with self._lock:
            candidate = (
                self._vault.get_edition(candidate_version)
                if candidate_version is not None
                else self._vault.current_edition()
            )
            if receipt_ids:
                receipts = [r for rid in receipt_ids if (r := self._receipts.get_receipt(rid)) is not None]
            else:
                receipts = self._receipts.fetch_all_receipts()

            parent = (
                self._vault.get_edition(candidate.parent_version)
                if candidate.parent_version is not None
                else None
            )
            edition_changes = (
                diff_corrosion_usage(parent.payload, candidate.payload) if parent is not None else ()
            )

            verdicts: list[ProcurementVerdict] = []
            protected_count = 0
            for receipt in receipts:
                existing = self._states.get_state_row(receipt.receipt_id)
                same_event = (
                    existing is not None
                    and existing["manual_review_id"] is not None
                    and is_manual_terminal_state(str(existing["procurement_state"]))
                    and int(existing["impact_vocab_version"] or -1) == candidate.version
                )
                if same_event and existing is not None:
                    verdict = ProcurementVerdict.from_dict(json.loads(str(existing["verdict_json"])))
                    verdicts.append(verdict)
                    protected_count += 1
                    continue
                verdict = self.adjudicate_receipt(receipt, candidate_edition=candidate, persist=True)
                verdicts.append(verdict)

            affected_ids = tuple(
                v.receipt_id for v in verdicts if v.procurement_state == STATE_SUSPENDED_WITHDRAWN_BASIS
            )
            state_counts: dict[str, int] = {}
            usable = 0
            for verdict in verdicts:
                state_counts[verdict.procurement_state] = state_counts.get(verdict.procurement_state, 0) + 1
                usable += int(verdict.usable_for_procurement)

            return WithdrawalImpactReport(
                scan_id=f"SCAN-{utc_now_iso().replace('-', '').replace(':', '')}-{uuid.uuid4().hex[:8]}",
                scanned_at_utc=utc_now_iso(),
                candidate_version=candidate.version,
                candidate_config_hash=candidate.config_hash,
                parent_version=candidate.parent_version,
                total_receipts=self._receipts.count_receipts(),
                adjudicated_count=len(verdicts),
                affected_count=state_counts.get(STATE_SUSPENDED_WITHDRAWN_BASIS, 0),
                purchase_ready_count=usable,
                blocked_count=state_counts.get(STATE_BLOCKED_NOT_PURCHASABLE, 0)
                + state_counts.get(STATE_REVIEW_UPHELD, 0),
                review_required_count=state_counts.get(STATE_REVIEW_REQUIRED, 0),
                review_protected_count=protected_count,
                affected_receipt_ids=affected_ids,
                withdrawal_changes=edition_changes,
                verdicts=tuple(verdicts),
            )

    # ------------------------------------------------------------------ review
    def review_receipt(
        self,
        receipt_id: str,
        idempotency_key: str | None = None,
        decision: str = "RECHECK",
        reviewer: str = "procurement-reviewer",
        note: str = "",
        target_version: int | None = None,
    ) -> ProcurementReviewRecord:
        """Submit (or replay) a review; identical review keys return the same record."""
        decision_norm = str(decision or "RECHECK").strip().upper()
        if decision_norm not in REVIEW_DECISIONS:
            raise ProcurementReviewError(
                "INVALID_REVIEW_DECISION",
                f"decision must be one of {REVIEW_DECISIONS}, got {decision!r}",
            )
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ProcurementReviewError("INVALID_REVIEWER", "reviewer must be a non-empty string")
        note_text = str(note or "")
        receipt = self._receipts.get_receipt(str(receipt_id))
        if receipt is None:
            raise ProcurementReviewError("RECEIPT_NOT_FOUND", f"receipt {receipt_id} does not exist")

        key = (idempotency_key or "").strip() or _derive_review_key(
            receipt.receipt_id, decision_norm, reviewer.strip(), note_text, target_version
        )
        with self._lock:
            existing_row = self._states.get_review_by_key(key)
            if existing_row is not None:
                return self._record_from_row(existing_row, replayed=True)

            review_id = _review_id_for_key(key)
            # Review evidence is pinned to the edition that withdrew the basis (the
            # persisted impact edition) unless the caller names an explicit edition.
            # Rollback therefore cannot make a recheck silently pass against v1.
            replay_target = target_version
            if replay_target is None:
                state_row = self._states.get_state_row(receipt.receipt_id)
                impact_version = state_row["impact_vocab_version"] if state_row else None
                if impact_version is not None:
                    replay_target = int(impact_version)

            system_verdict = self.adjudicate_receipt(
                receipt, candidate_version=replay_target, persist=False
            )
            effective = manual_review_verdict(system_verdict, decision_norm, review_id)

            row = self._states.insert_review(
                review_id=review_id,
                idempotency_key=key,
                receipt_id=receipt.receipt_id,
                decision=decision_norm,
                reviewer=reviewer.strip(),
                note=note_text,
                verdict=effective,
            )
            self._states.upsert_verdict(effective)
            return self._record_from_row(row, replayed=False)

    def list_reviews(self, receipt_id: str | None = None, limit: int = 100) -> list[ProcurementReviewRecord]:
        rows = self._states.list_reviews(receipt_id=receipt_id, limit=limit)
        return [self._record_from_row(row, replayed=False) for row in rows]

    # Descriptive aliases for the system's scope-ruling entry point.
    def adjudicate_withdrawal_scope(
        self,
        candidate_version: int | None = None,
        receipt_ids: list[str] | tuple[str, ...] | None = None,
    ) -> WithdrawalImpactReport:
        return self.run_impact_scan(candidate_version=candidate_version, receipt_ids=receipt_ids)

    def adjudicate_disable_scope(
        self,
        candidate_version: int | None = None,
        receipt_ids: list[str] | tuple[str, ...] | None = None,
    ) -> WithdrawalImpactReport:
        return self.run_impact_scan(candidate_version=candidate_version, receipt_ids=receipt_ids)

    def review(self, receipt_id: str, **kwargs: Any) -> ProcurementReviewRecord:
        return self.review_receipt(receipt_id=receipt_id, **kwargs)

    @staticmethod
    def _record_from_row(row: dict[str, Any], replayed: bool) -> ProcurementReviewRecord:
        verdict = json.loads(str(row["verdict_json"]))
        return ProcurementReviewRecord(
            review_id=str(row["review_id"]),
            idempotency_key=str(row["idempotency_key"]),
            receipt_id=str(row["receipt_id"]),
            decision=str(row["decision"]),
            reviewer=str(row["reviewer"]),
            note=str(row["note"]),
            replayed=replayed,
            attempt_no=int(row["attempt_no"]),
            verdict=verdict,
            created_at_utc=str(row["created_at_utc"]),
            updated_at_utc=str(row["updated_at_utc"]),
        )
