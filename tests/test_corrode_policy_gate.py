"""Unit tests for priority-arbitrated corrosion gate and UTC half-open windows."""

from __future__ import annotations

import random
import unittest

from sieve_mesh_query.corrode_policy_gate import (
    AlloyExposureRequest,
    CorrodePolicyGateService,
    CorrosionPolicyError,
)


class TestCorrodePolicyGate(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = CorrodePolicyGateService()
        self.rules = [
            {
                "rule_id": "R-DEFAULT",
                "category": "default",
                "priority": 100,
                "medium": "*",
                "blocked_alloys": [],
                "window_start_utc": "2026-01-01T00:00:00Z",
                "window_end_utc": "2027-01-01T00:00:00Z",
                "action": "ALLOW",
                "reason": "Default dry screening",
            },
            {
                "rule_id": "R-TEMP",
                "category": "temp_window",
                "priority": 200,
                "medium": "chloride_brine",
                "blocked_alloys": ["SUS304"],
                "max_temp_c": 80.0,
                "window_start_utc": "2026-06-01T00:00:00Z",
                "window_end_utc": "2026-12-01T00:00:00Z",
                "action": "RESTRICT",
                "reason": "Thermal limit",
            },
            {
                "rule_id": "R-CL",
                "category": "chloride_limit",
                "priority": 300,
                "medium": "chloride_brine",
                "blocked_alloys": ["SUS304"],
                "chloride_ppm_max": 150.0,
                "window_start_utc": "2026-06-01T00:00:00Z",
                "window_end_utc": "2026-12-01T00:00:00Z",
                "action": "BLOCK",
                "reason": "Chloride pitting limit",
            },
            {
                "rule_id": "R-ACID",
                "category": "acid_ban",
                "priority": 400,
                "medium": "chloride_brine",
                "blocked_alloys": ["SUS304"],
                "max_ph": 3.0,
                "window_start_utc": "2026-06-01T00:00:00Z",
                "window_end_utc": "2026-12-01T00:00:00Z",
                "action": "BLOCK",
                "reason": "Acidic brine ban",
            },
        ]

    def test_priority_hierarchy_acid_ban_beats_all_lower_rules(self) -> None:
        req = AlloyExposureRequest(
            alloy="SUS304",
            medium="chloride_brine",
            eval_timestamp_utc="2026-09-15T10:00:00Z",
            temp_c=95.0,
            chloride_ppm=500.0,
            ph=1.5,
        )
        decision = self.gate.evaluate(req, override_rules=self.rules)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.winning_rule_id, "R-ACID")
        self.assertEqual(decision.winning_category, "acid_ban")
        self.assertEqual(decision.matched_rule_ids, ("R-ACID", "R-CL", "R-TEMP", "R-DEFAULT"))

    def test_rule_order_shuffling_is_strictly_invariant(self) -> None:
        req = AlloyExposureRequest(
            alloy="SUS304",
            medium="chloride_brine",
            eval_timestamp_utc="2026-09-15T10:00:00Z",
            temp_c=95.0,
            chloride_ppm=500.0,
            ph=6.5,
        )
        baseline = self.gate.evaluate(req, override_rules=self.rules)
        rng = random.Random(6704)
        for _ in range(10):
            shuffled = list(self.rules)
            rng.shuffle(shuffled)
            current = self.gate.evaluate(req, override_rules=shuffled)
            self.assertEqual(current.winning_rule_id, baseline.winning_rule_id)
            self.assertEqual(current.action, baseline.action)
            self.assertEqual(current.matched_rule_ids, baseline.matched_rule_ids)

    def test_strict_half_open_utc_boundary_start_inclusive_end_exclusive(self) -> None:
        window_rule = [
            {
                "rule_id": "R-CAMPAIGN",
                "category": "chloride_limit",
                "priority": 300,
                "medium": "chloride_brine",
                "blocked_alloys": ["SUS304"],
                "chloride_ppm_max": 100.0,
                "window_start_utc": "2026-06-01T00:00:00Z",
                "window_end_utc": "2026-07-01T00:00:00Z",
                "action": "BLOCK",
                "reason": "June campaign",
            }
        ]
        at_start = self.gate.evaluate(
            AlloyExposureRequest("SUS304", "chloride_brine", "2026-06-01T00:00:00Z", chloride_ppm=200.0),
            override_rules=window_rule,
        )
        at_end = self.gate.evaluate(
            AlloyExposureRequest("SUS304", "chloride_brine", "2026-07-01T00:00:00Z", chloride_ppm=200.0),
            override_rules=window_rule,
        )
        self.assertFalse(at_start.allowed)
        self.assertEqual(at_start.winning_rule_id, "R-CAMPAIGN")
        self.assertTrue(at_end.allowed)
        self.assertEqual(at_end.winning_rule_id, "IMPLICIT-ALLOW")

    def test_z_and_plus08_timestamps_normalize_to_identical_utc_bucket(self) -> None:
        window_rule = [
            {
                "rule_id": "R-TZ",
                "category": "chloride_limit",
                "priority": 300,
                "medium": "chloride_brine",
                "blocked_alloys": ["SUS304"],
                "chloride_ppm_max": 100.0,
                "window_start_utc": "2026-06-01T08:00:00+08:00",
                "window_end_utc": "2026-06-02T08:00:00+08:00",
                "action": "BLOCK",
                "reason": "24h UTC-normalized campaign",
            }
        ]
        d_utc = self.gate.evaluate(
            AlloyExposureRequest("SUS304", "chloride_brine", "2026-06-01T00:00:00Z", chloride_ppm=300.0),
            override_rules=window_rule,
        )
        d_cst = self.gate.evaluate(
            AlloyExposureRequest("SUS304", "chloride_brine", "2026-06-01T08:00:00+08:00", chloride_ppm=300.0),
            override_rules=window_rule,
        )
        self.assertEqual(d_utc.eval_timestamp_utc, d_cst.eval_timestamp_utc)
        self.assertEqual(d_utc.allowed, d_cst.allowed)
        self.assertFalse(d_utc.allowed)

    def test_overlapping_campaign_windows_emit_conflict_marker(self) -> None:
        overlapping = [
            {
                "rule_id": "R-CL-A",
                "category": "chloride_limit",
                "priority": 300,
                "medium": "chloride_brine",
                "blocked_alloys": ["SUS304"],
                "chloride_ppm_max": 150.0,
                "window_start_utc": "2026-06-01T00:00:00Z",
                "window_end_utc": "2026-08-01T00:00:00Z",
                "action": "BLOCK",
                "reason": "Window A",
            },
            {
                "rule_id": "R-CL-B",
                "category": "chloride_limit",
                "priority": 310,
                "medium": "chloride_brine",
                "blocked_alloys": ["SUS304"],
                "chloride_ppm_max": 120.0,
                "window_start_utc": "2026-07-01T00:00:00Z",
                "window_end_utc": "2026-09-01T00:00:00Z",
                "action": "BLOCK",
                "reason": "Window B",
            },
        ]
        decision = self.gate.evaluate(
            AlloyExposureRequest("SUS304", "chloride_brine", "2026-07-15T00:00:00Z", chloride_ppm=300.0),
            override_rules=overlapping,
        )
        self.assertTrue(decision.overlap_conflicts)
        self.assertIn("WINDOW_OVERLAP_CONFLICT", decision.overlap_conflicts[0])

    def test_inverted_window_or_invalid_timestamp_raises_error(self) -> None:
        bad_rule = [
            {
                "rule_id": "R-BAD-WIN",
                "category": "default",
                "priority": 100,
                "medium": "*",
                "blocked_alloys": [],
                "window_start_utc": "2026-08-01T00:00:00Z",
                "window_end_utc": "2026-08-01T00:00:00Z",
                "action": "ALLOW",
                "reason": "Zero-length window",
            }
        ]
        with self.assertRaises(CorrosionPolicyError):
            self.gate.evaluate(
                AlloyExposureRequest("SUS316L", "inert_powder", "2026-08-01T00:00:00Z"),
                override_rules=bad_rule,
            )
        with self.assertRaises(CorrosionPolicyError):
            self.gate.evaluate(
                AlloyExposureRequest("SUS316L", "inert_powder", "not-a-timestamp"),
                override_rules=self.rules,
            )


if __name__ == "__main__":
    unittest.main()
