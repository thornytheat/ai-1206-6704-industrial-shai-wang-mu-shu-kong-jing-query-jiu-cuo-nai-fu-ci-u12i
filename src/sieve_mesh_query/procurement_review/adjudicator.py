"""Pure procurement adjudication: same-edition replay, withdrawal diff, scope classification.

The adjudicator never writes state and never archives receipts.  It reconstructs the
exact corrosion evaluation of an old receipt from the evidence frozen on the receipt
(evaluation context + archived policy decision) and replays it against the immutable
dictionary snapshot bound to the receipt, then against the withdrawing edition.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sieve_mesh_query.corrode_policy_gate.contracts import AlloyExposureRequest, PolicyDecision
from sieve_mesh_query.corrode_policy_gate.policy_arbiter import arbitrate_policy, compile_policy_rules
from sieve_mesh_query.mesh_vocab_vault.contracts import VocabEdition
from sieve_mesh_query.sieve_receipt_box.contracts import SieveBlockReceipt
from sieve_mesh_query.procurement_review.contracts import (
    REASON_BASIS_STILL_VALID,
    REASON_EVIDENCE_INCOMPLETE,
    REASON_MANUAL_CLEARED,
    REASON_MANUAL_UPHELD,
    REASON_ORIGINAL_BLOCK,
    REASON_READY,
    REASON_WINDOW_OVERLAP,
    REASON_WITHDRAWN_BASIS,
    STATE_BLOCKED_NOT_PURCHASABLE,
    STATE_PURCHASE_READY,
    STATE_REVIEW_REQUIRED,
    STATE_SUSPENDED_WITHDRAWN_BASIS,
    ProcurementVerdict,
    procurement_usable,
)


def utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_exposure_request(receipt: SieveBlockReceipt) -> AlloyExposureRequest | None:
    """Rebuild the original corrosion exposure request from frozen receipt evidence."""
    ctx = receipt.evaluation_context
    if isinstance(ctx, dict) and ctx.get("alloy") and ctx.get("medium") is not None:
        return AlloyExposureRequest(
            alloy=str(ctx.get("canonical_alloy") or ctx["alloy"]),
            medium=str(ctx["medium"]),
            eval_timestamp_utc=str(ctx.get("eval_timestamp_utc") or "2026-09-15T08:30:00Z"),
            temp_c=float(ctx.get("temp_c", 25.0)),
            chloride_ppm=float(ctx.get("chloride_ppm", 0.0)),
            ph=float(ctx.get("ph", 7.0)),
        )
    policy = receipt.policy_decision
    if isinstance(policy, dict) and policy.get("alloy") and policy.get("medium") is not None:
        # Legacy-ish evidence: policy outcome is frozen but exposure knobs are not;
        # replay still works with neutral defaults for threshold rules, which is only
        # sufficient when the archived decision carries no threshold dependence.
        return AlloyExposureRequest(
            alloy=str(policy["alloy"]),
            medium=str(policy["medium"]),
            eval_timestamp_utc=str(policy.get("eval_timestamp_utc") or "2026-09-15T08:30:00Z"),
        )
    return None


def replay_policy(
    payload: dict[str, Any],
    req: AlloyExposureRequest,
    config_hash: str,
) -> PolicyDecision:
    """Compile and arbitrate a dictionary payload against one frozen exposure request."""
    compiled = compile_policy_rules(payload.get("corrosion_rules", []))
    return arbitrate_policy(compiled, req, config_hash=config_hash, cache_hit=False)


def _rule_usage_label(rule: dict[str, Any]) -> str:
    """Human-readable descriptor of the corrosion usage a rule governs."""
    category = str(rule.get("category", "default"))
    medium = str(rule.get("medium", "*"))
    alloys = ",".join(str(a) for a in rule.get("blocked_alloys", [])) or "*"
    conditions: list[str] = []
    if rule.get("max_ph") is not None:
        conditions.append(f"ph<={rule['max_ph']}")
    if rule.get("chloride_ppm_max") is not None:
        conditions.append(f"cl<={rule['chloride_ppm_max']}ppm")
    if rule.get("max_temp_c") is not None:
        conditions.append(f"T>{rule['max_temp_c']}C")
    cond = f"[{','.join(conditions)}]" if conditions else ""
    return f"{category}:{medium}:{alloys}{cond}"


def diff_corrosion_usage(
    origin_payload: dict[str, Any],
    candidate_payload: dict[str, Any],
) -> tuple[dict[str, Any], ...]:
    """Structural diff of corrosion rule semantics identifying withdrawn usages.

    A "corrosion-resistant usage" is the sanction a rule grants/denies for an alloy
    in a medium under conditions.  The diff is rule-id keyed and deterministic.
    """
    origin_rules = {str(r.get("rule_id")): r for r in origin_payload.get("corrosion_rules", []) if r.get("rule_id")}
    candidate_rules = {
        str(r.get("rule_id")): r for r in candidate_payload.get("corrosion_rules", []) if r.get("rule_id")
    }
    changes: list[dict[str, Any]] = []

    for rule_id in sorted(set(origin_rules) | set(candidate_rules)):
        old = origin_rules.get(rule_id)
        new = candidate_rules.get(rule_id)
        if old is None:
            changes.append(
                {
                    "change_type": "RULE_ADDED",
                    "rule_id": rule_id,
                    "usage": _rule_usage_label(new or {}),
                    "detail": "New corrosion rule introduced in candidate edition",
                }
            )
            continue
        if new is None:
            changes.append(
                {
                    "change_type": "RULE_WITHDRAWN",
                    "rule_id": rule_id,
                    "usage": _rule_usage_label(old),
                    "detail": "Corrosion rule removed; the usage basis it provided is withdrawn",
                }
            )
            continue

        old_alloys = {str(a).upper() for a in old.get("blocked_alloys", [])}
        new_alloys = {str(a).upper() for a in new.get("blocked_alloys", [])}
        added = sorted(new_alloys - old_alloys)
        removed = sorted(old_alloys - new_alloys)
        if added:
            changes.append(
                {
                    "change_type": "BLOCKED_ALLOY_ADDED",
                    "rule_id": rule_id,
                    "usage": _rule_usage_label(new),
                    "withdrawn_usage": f"{','.join(added)} no longer sanctioned under {_rule_usage_label(new)}",
                    "added_alloys": added,
                    "removed_alloys": removed,
                    "detail": "Candidate edition withdraws corrosion-resistance sanction for newly blocked alloys",
                }
            )
        if removed:
            changes.append(
                {
                    "change_type": "BLOCKED_ALLOY_REMOVED",
                    "rule_id": rule_id,
                    "usage": _rule_usage_label(new),
                    "removed_alloys": removed,
                    "detail": "Alloys removed from blocking list (relaxation, not a withdrawal)",
                }
            )

        for field_name, code in (
            ("chloride_ppm_max", "CHLORIDE_LIMIT_CHANGED"),
            ("max_ph", "PH_BOUNDARY_CHANGED"),
            ("max_temp_c", "TEMP_LIMIT_CHANGED"),
        ):
            old_val = old.get(field_name)
            new_val = new.get(field_name)
            if old_val is None or new_val is None:
                continue
            try:
                old_num = float(old_val)
                new_num = float(new_val)
            except (TypeError, ValueError):
                continue
            if old_num == new_num:
                continue
            changes.append(
                {
                    "change_type": code,
                    "rule_id": rule_id,
                    "usage": _rule_usage_label(new),
                    "field": field_name,
                    "old_value": old_num,
                    "new_value": new_num,
                    "direction": "tightened" if new_num < old_num else "relaxed",
                    "detail": f"{field_name} changed from {old_num} to {new_num}",
                }
            )

        old_action = str(old.get("action", "ALLOW")).upper()
        new_action = str(new.get("action", "ALLOW")).upper()
        if old_action in {"ALLOW", "RESTRICT"} and new_action in {"BLOCK", "BAN", "DENY"}:
            changes.append(
                {
                    "change_type": "ACTION_TIGHTENED",
                    "rule_id": rule_id,
                    "usage": _rule_usage_label(new),
                    "old_action": old_action,
                    "new_action": new_action,
                    "detail": "Rule action tightened to hard block, withdrawing the prior usage allowance",
                }
            )
    return tuple(changes)


def build_initial_verdict(receipt: SieveBlockReceipt) -> ProcurementVerdict:
    """Mark a receipt immediately after archival from its own frozen outcome.

    This is the archive-time default; cross-edition withdrawal impact is established
    later by the impact scan and persisted as a sticky adjudication state.
    """
    overlap = any(code == "WINDOW_OVERLAP_CONFLICT" for code in receipt.block_codes)
    if receipt.status == "BLOCKED":
        return ProcurementVerdict(
            receipt_id=receipt.receipt_id,
            procurement_state=STATE_BLOCKED_NOT_PURCHASABLE,
            usable_for_procurement=False,
            reason_codes=(REASON_ORIGINAL_BLOCK, *receipt.block_codes),
            origin_vocab_version=receipt.vocab_version,
            origin_config_hash=receipt.config_hash,
            adjudicated_vocab_version=receipt.vocab_version,
            adjudicated_config_hash=receipt.config_hash,
            origin_policy=receipt.policy_decision,
            source="ARCHIVE_INITIAL",
        )
    if overlap:
        return ProcurementVerdict(
            receipt_id=receipt.receipt_id,
            procurement_state=STATE_REVIEW_REQUIRED,
            usable_for_procurement=False,
            reason_codes=(REASON_WINDOW_OVERLAP,),
            origin_vocab_version=receipt.vocab_version,
            origin_config_hash=receipt.config_hash,
            adjudicated_vocab_version=receipt.vocab_version,
            adjudicated_config_hash=receipt.config_hash,
            origin_policy=receipt.policy_decision,
            source="ARCHIVE_INITIAL",
        )
    return ProcurementVerdict(
        receipt_id=receipt.receipt_id,
        procurement_state=STATE_PURCHASE_READY,
        usable_for_procurement=True,
        reason_codes=(REASON_READY,),
        origin_vocab_version=receipt.vocab_version,
        origin_config_hash=receipt.config_hash,
        adjudicated_vocab_version=receipt.vocab_version,
        adjudicated_config_hash=receipt.config_hash,
        origin_policy=receipt.policy_decision,
        source="ARCHIVE_INITIAL",
    )


def classify_impact(
    receipt: SieveBlockReceipt,
    origin_edition: VocabEdition,
    candidate_edition: VocabEdition,
    origin_decision: PolicyDecision | None,
    candidate_decision: PolicyDecision | None,
    changes: tuple[dict[str, Any], ...],
) -> ProcurementVerdict:
    """Deterministically adjudicate the precise disable scope for one receipt."""
    base = dict(
        receipt_id=receipt.receipt_id,
        origin_vocab_version=origin_edition.version,
        origin_config_hash=origin_edition.config_hash,
        adjudicated_vocab_version=candidate_edition.version,
        adjudicated_config_hash=candidate_edition.config_hash,
        withdrawal_changes=changes,
        source="IMPACT_SCAN",
    )

    if origin_decision is None or candidate_decision is None:
        return ProcurementVerdict(
            **base,
            procurement_state=STATE_REVIEW_REQUIRED,
            usable_for_procurement=False,
            reason_codes=(REASON_EVIDENCE_INCOMPLETE,),
            origin_policy=receipt.policy_decision,
            adjudicated_policy=None if candidate_decision is None else candidate_decision.as_dict(),
        )

    origin_dict = origin_decision.as_dict()
    candidate_dict = candidate_decision.as_dict()
    origin_allowed = bool(origin_decision.allowed)
    candidate_allowed = bool(candidate_decision.allowed)

    # The receipt was already a hard block under the dictionary edition it was born
    # from: it is not a withdrawal casualty and must never be "recovered" by rollback.
    if receipt.status == "BLOCKED" or not origin_allowed:
        return ProcurementVerdict(
            **base,
            procurement_state=STATE_BLOCKED_NOT_PURCHASABLE,
            usable_for_procurement=False,
            reason_codes=(
                REASON_ORIGINAL_BLOCK,
                f"ORIGIN_WINNING_RULE:{origin_decision.winning_rule_id}",
                *receipt.block_codes,
            ),
            origin_policy=origin_dict,
            adjudicated_policy=candidate_dict,
        )

    # The receipt's procurement-critical corrosion allowance is denied by the candidate
    # edition: this exact receipt used a basis that the edition withdrew -> suspend it.
    if not candidate_allowed:
        return ProcurementVerdict(
            **base,
            procurement_state=STATE_SUSPENDED_WITHDRAWN_BASIS,
            usable_for_procurement=False,
            reason_codes=(
                REASON_WITHDRAWN_BASIS,
                f"WITHDRAWN_RULE:{candidate_decision.winning_rule_id}",
                f"ORIGIN_ALLOW_RULE:{origin_decision.winning_rule_id}",
                f"ALLOY:{candidate_decision.alloy}",
                f"MEDIUM:{candidate_decision.medium}",
            ),
            origin_policy=origin_dict,
            adjudicated_policy=candidate_dict,
        )

    if origin_decision.overlap_conflicts:
        return ProcurementVerdict(
            **base,
            procurement_state=STATE_REVIEW_REQUIRED,
            usable_for_procurement=False,
            reason_codes=(
                REASON_WINDOW_OVERLAP,
                *[f"OVERLAP:{code}" for code in origin_decision.overlap_conflicts],
            ),
            origin_policy=origin_dict,
            adjudicated_policy=candidate_dict,
        )

    # Aliases may look identical on the receipt, but the corrosion basis is still
    # sanctioned under the adjudicated edition: this order stays purchasable.
    return ProcurementVerdict(
        **base,
        procurement_state=STATE_PURCHASE_READY,
        usable_for_procurement=procurement_usable(STATE_PURCHASE_READY),
        reason_codes=(
            REASON_BASIS_STILL_VALID,
            f"ADJUDICATED_RULE:{candidate_decision.winning_rule_id}",
            f"ORIGIN_ALLOW_RULE:{origin_decision.winning_rule_id}",
        ),
        origin_policy=origin_dict,
        adjudicated_policy=candidate_dict,
    )


def manual_review_verdict(system_verdict: ProcurementVerdict, decision: str, review_id: str) -> ProcurementVerdict:
    """Apply an explicit reviewer decision onto the system verdict."""
    if decision == "CLEAR":
        state = "REVIEW_CLEARED"
        codes = (REASON_MANUAL_CLEARED, *system_verdict.reason_codes)
        usable = True
    elif decision == "UPHOLD":
        state = "REVIEW_UPHELD"
        codes = (REASON_MANUAL_UPHELD, *system_verdict.reason_codes)
        usable = False
    else:  # RECHECK keeps the system classification but records the review linkage.
        return replace(system_verdict, source="REVIEW", review_id=review_id)

    return ProcurementVerdict(
        receipt_id=system_verdict.receipt_id,
        procurement_state=state,
        usable_for_procurement=usable,
        reason_codes=tuple(dict.fromkeys(codes)),
        origin_vocab_version=system_verdict.origin_vocab_version,
        origin_config_hash=system_verdict.origin_config_hash,
        adjudicated_vocab_version=system_verdict.adjudicated_vocab_version,
        adjudicated_config_hash=system_verdict.adjudicated_config_hash,
        origin_policy=system_verdict.origin_policy,
        adjudicated_policy=system_verdict.adjudicated_policy,
        withdrawal_changes=system_verdict.withdrawal_changes,
        source="REVIEW",
        review_id=review_id,
    )


def is_manual_terminal_state(state: str) -> bool:
    return state in {"REVIEW_CLEARED", "REVIEW_UPHELD"}


__all__ = [
    "build_initial_verdict",
    "classify_impact",
    "diff_corrosion_usage",
    "extract_exposure_request",
    "is_manual_terminal_state",
    "manual_review_verdict",
    "replay_policy",
    "utc_now_iso",
]
