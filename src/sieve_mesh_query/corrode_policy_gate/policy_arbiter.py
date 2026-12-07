"""Priority arbitration and UTC half-open [start, end) window engine."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sieve_mesh_query.corrode_policy_gate.contracts import (
    AlloyExposureRequest,
    CATEGORY_PRIORITY,
    CorrosionPolicyError,
    PolicyDecision,
    PolicyRule,
)


def parse_utc_timestamp(raw_ts: str) -> datetime:
    """Parse ISO-8601 timestamp (supporting Z and explicit offsets) into UTC datetime."""
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        raise CorrosionPolicyError("EMPTY_TIMESTAMP", "timestamp must be a non-empty ISO-8601 string")
    text = raw_ts.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise CorrosionPolicyError("INVALID_TIMESTAMP", f"Cannot parse ISO timestamp '{raw_ts}': {exc}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compile_policy_rules(raw_rules: list[dict[str, Any]]) -> tuple[PolicyRule, ...]:
    """Compile and deterministically sort rules independent of input ordering."""
    compiled: list[PolicyRule] = []
    for item in raw_rules:
        category = str(item.get("category", "default")).strip().lower()
        cat_rank = CATEGORY_PRIORITY.get(category, 100)
        explicit_pri = int(item.get("priority", cat_rank))
        # Enforce strict category hierarchy even if raw priority field drifts.
        effective_priority = cat_rank * 1000 + explicit_pri
        start_dt = parse_utc_timestamp(str(item.get("window_start_utc", "1970-01-01T00:00:00Z")))
        end_dt = parse_utc_timestamp(str(item.get("window_end_utc", "2099-01-01T00:00:00Z")))
        if end_dt <= start_dt:
            raise CorrosionPolicyError(
                "INVALID_HALF_OPEN_WINDOW",
                f"Rule {item.get('rule_id')} has window_end_utc <= window_start_utc",
            )
        compiled.append(
            PolicyRule(
                rule_id=str(item["rule_id"]),
                category=category,
                priority=effective_priority,
                medium=str(item.get("medium", "*")).strip(),
                blocked_alloys=tuple(sorted(str(a).upper() for a in item.get("blocked_alloys", []))),
                action=str(item.get("action", "ALLOW")).upper(),
                reason=str(item.get("reason", "")),
                window_start_utc=start_dt,
                window_end_utc=end_dt,
                max_temp_c=None if item.get("max_temp_c") is None else float(item["max_temp_c"]),
                chloride_ppm_max=None if item.get("chloride_ppm_max") is None else float(item["chloride_ppm_max"]),
                max_ph=None if item.get("max_ph") is None else float(item["max_ph"]),
            )
        )
    compiled.sort(key=lambda r: (-r.priority, r.rule_id))
    return tuple(compiled)


def is_rule_active_at(rule: PolicyRule, eval_dt: datetime) -> bool:
    """Check strict half-open membership: window_start_utc <= eval_dt < window_end_utc."""
    return rule.window_start_utc <= eval_dt < rule.window_end_utc


def _rule_matches_exposure(rule: PolicyRule, req: AlloyExposureRequest) -> bool:
    alloy_upper = req.alloy.upper()
    if rule.medium != "*" and rule.medium.lower() != req.medium.lower():
        return False
    if rule.category == "default":
        return True

    alloy_listed = alloy_upper in rule.blocked_alloys
    if rule.category == "acid_ban":
        ph_triggered = rule.max_ph is None or req.ph <= rule.max_ph
        return alloy_listed and ph_triggered
    if rule.category == "chloride_limit":
        cl_triggered = rule.chloride_ppm_max is None or req.chloride_ppm > rule.chloride_ppm_max
        return alloy_listed and cl_triggered
    if rule.category == "temp_window":
        temp_triggered = rule.max_temp_c is None or req.temp_c > rule.max_temp_c
        return alloy_listed or temp_triggered
    return alloy_listed


def detect_window_overlaps(rules: tuple[PolicyRule, ...]) -> tuple[str, ...]:
    """Detect overlapping half-open windows within the same (category, medium)."""
    conflicts: list[str] = []
    ordered = sorted(rules, key=lambda r: (r.category, r.medium, r.window_start_utc, r.rule_id))
    for i in range(len(ordered)):
        left = ordered[i]
        for j in range(i + 1, len(ordered)):
            right = ordered[j]
            if (left.category, left.medium) != (right.category, right.medium):
                continue
            if right.window_start_utc < left.window_end_utc and left.window_start_utc < right.window_end_utc:
                conflicts.append(
                    f"WINDOW_OVERLAP_CONFLICT:{left.rule_id}[{left.window_start_utc.isoformat()},{left.window_end_utc.isoformat()})"
                    f"~{right.rule_id}[{right.window_start_utc.isoformat()},{right.window_end_utc.isoformat()})"
                )
    return tuple(sorted(conflicts))


def arbitrate_policy(
    compiled_rules: tuple[PolicyRule, ...],
    req: AlloyExposureRequest,
    config_hash: str,
    cache_hit: bool,
) -> PolicyDecision:
    """Evaluate active rules at normalized UTC instant and arbitrate by strict priority."""
    eval_dt = parse_utc_timestamp(req.eval_timestamp_utc)
    active_rules = tuple(rule for rule in compiled_rules if is_rule_active_at(rule, eval_dt))
    matched = [rule for rule in active_rules if _rule_matches_exposure(rule, req)]
    matched.sort(key=lambda r: (-r.priority, r.rule_id))

    overlaps = detect_window_overlaps(tuple(matched))
    if not matched:
        return PolicyDecision(
            alloy=req.alloy.upper(),
            medium=req.medium,
            eval_timestamp_utc=eval_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            allowed=True,
            action="ALLOW",
            winning_rule_id="IMPLICIT-ALLOW",
            winning_category="default",
            winning_priority=100,
            reason="No active corrosion restriction matched exposure parameters",
            config_hash=config_hash,
            cache_hit=cache_hit,
            matched_rule_ids=(),
            overlap_conflicts=overlaps,
        )

    winner = matched[0]
    allowed = winner.action not in {"BLOCK", "BAN", "DENY"}
    return PolicyDecision(
        alloy=req.alloy.upper(),
        medium=req.medium,
        eval_timestamp_utc=eval_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        allowed=allowed,
        action=winner.action,
        winning_rule_id=winner.rule_id,
        winning_category=winner.category,
        winning_priority=winner.priority,
        reason=winner.reason,
        config_hash=config_hash,
        cache_hit=cache_hit,
        matched_rule_ids=tuple(r.rule_id for r in matched),
        overlap_conflicts=overlaps,
    )
