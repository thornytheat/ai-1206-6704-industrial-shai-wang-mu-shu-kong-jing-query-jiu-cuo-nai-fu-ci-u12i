"""Unit tests for config-hash-bound sieve receipt archive and atomic JSON export."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sieve_mesh_query.core import ConfigInvalidationHub, MeshWalStore
from sieve_mesh_query.corrode_policy_gate import PolicyDecision
from sieve_mesh_query.mesh_vocab_vault import MeshVocabVaultService
from sieve_mesh_query.sieve_prob_cal import CalibrationOutcome
from sieve_mesh_query.sieve_receipt_box import ReceiptArchiveError, SieveReceiptBoxService
from sieve_mesh_query.wire_alias_dag import RewriteTreeResult, SubstitutionBlockSlip


class TestSieveReceiptBox(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = ConfigInvalidationHub()
        self.store = MeshWalStore(db_path=Path(self.tmp.name) / "receipts.sqlite3", hub=self.hub)
        self.vault = MeshVocabVaultService(store=self.store)
        self.box = SieveReceiptBoxService(store=self.store, vault=self.vault)
        self.hub.register("sieve_receipt_box", self.box.on_config_invalidated)

    def _sample_inputs(self, is_ood: bool = False, allowed: bool = True, req_block: bool = False):
        slips = ()
        if req_block:
            slips = (
                SubstitutionBlockSlip(
                    block_code="OPEN_AREA_MISMATCH",
                    src="plain_weave",
                    dst="dutch_twill",
                    edge_type="weave",
                    src_open_pct=34.3,
                    dst_open_pct=12.3,
                    open_area_delta_pct=22.0,
                    reason="Open-area shift exceeds tolerance",
                    scope="REQUESTED_SUBSTITUTE",
                ),
            )
        rt = RewriteTreeResult(
            source_terms=("SUS316L", "plain_weave"),
            canonical_branches=(),
            blocked_slips=slips,
            detected_cycles=(),
            pruned_cycle_edges=(),
            config_hash=self.vault.current_config_hash(),
            cache_hit=False,
        )
        pd = PolicyDecision(
            alloy="SUS316L",
            medium="inert_powder",
            eval_timestamp_utc="2026-09-15T08:30:00Z",
            allowed=allowed,
            action="ALLOW" if allowed else "BLOCK",
            winning_rule_id="POL-DEF-00" if allowed else "POL-ACID-01",
            winning_category="default" if allowed else "acid_ban",
            winning_priority=100 if allowed else 400,
            reason="Test",
            config_hash=self.vault.current_config_hash(),
            cache_hit=False,
        )
        cal = CalibrationOutcome(
            logits=(4.0, 2.0),
            temperature=1.35,
            calibrated_probs=(0.81, 0.19),
            decimal_probs=("0.810000", "0.190000"),
            decimal_sum="1.000000",
            unity_verified=True,
            logsumexp_value=3.1,
            helmholtz_free_energy=-4.2 if not is_ood else -1.1,
            max_confidence=0.81,
            is_ood=is_ood,
            ood_reason="HIGH_FREE_ENERGY" if is_ood else None,
            domain_token_ratio=0.9 if not is_ood else 0.0,
        )
        return rt, pd, cal

    def test_archive_normalized_and_blocked_receipts(self) -> None:
        ed = self.vault.current_edition()
        rt1, pd1, cal1 = self._sample_inputs(is_ood=False, allowed=True, req_block=False)
        r_ok = self.box.archive_evaluation("Q-1", "200目 SUS316L", rt1, pd1, cal1, ed.version, ed.config_hash)
        self.assertEqual(r_ok.status, "NORMALIZED")

        rt2, pd2, cal2 = self._sample_inputs(is_ood=False, allowed=True, req_block=True)
        r_blk = self.box.archive_evaluation("Q-2", "200目 plain_weave", rt2, pd2, cal2, ed.version, ed.config_hash)
        self.assertEqual(r_blk.status, "BLOCKED")
        self.assertTrue(any("OPEN_AREA_MISMATCH" in code for code in r_blk.block_codes))

    def test_active_only_cache_hits_and_invalidates_on_vocab_publish(self) -> None:
        ed1 = self.vault.current_edition()
        rt, pd, cal = self._sample_inputs()
        self.box.archive_evaluation("Q-V1", "200目 SUS316L", rt, pd, cal, ed1.version, ed1.config_hash)

        rows1, hit1 = self.box.list_receipts(active_only=True)
        self.assertFalse(hit1)
        self.assertEqual(len(rows1), 1)

        rows2, hit2 = self.box.list_receipts(active_only=True)
        self.assertTrue(hit2)
        self.assertEqual(len(rows2), 1)

        new_payload = dict(ed1.payload)
        new_payload["synonym_edges"] = []
        self.vault.publish("vocab-v2", new_payload, expected_version=1)
        self.assertGreaterEqual(self.box.cache_stats()["invalidation_count"], 1)

        rows3, hit3 = self.box.list_receipts(active_only=True)
        self.assertFalse(hit3)
        self.assertEqual(len(rows3), 0)

    def test_atomic_json_export_succeeds_without_tmp_leftovers(self) -> None:
        ed = self.vault.current_edition()
        rt, pd, cal = self._sample_inputs(is_ood=True)
        self.box.archive_evaluation("Q-OOD", "A4打印纸", rt, pd, cal, ed.version, ed.config_hash)
        export_file = Path(self.tmp.name) / "exports" / "receipts.json"
        rep = self.box.export_receipts(export_file, active_only=True)
        self.assertTrue(rep.persisted)
        self.assertEqual(rep.fallback_mode, "DISK_ATOMIC")
        self.assertEqual(rep.exported_count, 1)
        loaded = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertEqual(loaded["active_config_hash"], ed.config_hash)
        self.assertEqual(loaded["count"], 1)
        leftover_tmps = list(export_file.parent.glob("*.tmp"))
        self.assertEqual(leftover_tmps, [])

    def test_readonly_export_parent_uses_memory_fallback_even_as_root(self) -> None:
        ed = self.vault.current_edition()
        rt, pd, cal = self._sample_inputs()
        self.box.archive_evaluation("Q-RO", "200目 SUS316L", rt, pd, cal, ed.version, ed.config_hash)
        blocker_file = Path(self.tmp.name) / "export_blocker"
        blocker_file.write_text("file-not-dir", encoding="utf-8")
        rep = self.box.export_receipts(blocker_file / "receipts.json", active_only=True)
        self.assertFalse(rep.persisted)
        self.assertEqual(rep.fallback_mode, "MEMORY_ONLY")
        self.assertEqual(rep.error_code, "READONLY_EXPORT_PARENT")

    def test_status_filter_returns_only_matching_receipts(self) -> None:
        ed = self.vault.current_edition()
        rt1, pd1, cal1 = self._sample_inputs(is_ood=False)
        rt2, pd2, cal2 = self._sample_inputs(is_ood=True)
        self.box.archive_evaluation("Q-OK", "200目 SUS316L", rt1, pd1, cal1, ed.version, ed.config_hash)
        self.box.archive_evaluation("Q-BAD", "打印纸", rt2, pd2, cal2, ed.version, ed.config_hash)
        blocked, _ = self.box.list_receipts(status="BLOCKED")
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0].query_id, "Q-BAD")

    def test_invalid_archive_arguments_raise_receipt_error(self) -> None:
        ed = self.vault.current_edition()
        rt, pd, cal = self._sample_inputs()
        with self.assertRaises(ReceiptArchiveError):
            self.box.archive_evaluation("   ", "200目", rt, pd, cal, ed.version, ed.config_hash)
        with self.assertRaises(ReceiptArchiveError):
            self.box.list_receipts(limit=0)


if __name__ == "__main__":
    unittest.main()
