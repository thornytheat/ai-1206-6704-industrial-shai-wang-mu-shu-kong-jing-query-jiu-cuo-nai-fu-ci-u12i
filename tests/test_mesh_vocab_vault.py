"""Unit tests for SQLite WAL optimistic locking, publish, rollback, and read-only fallback."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sieve_mesh_query.core import ConfigInvalidationHub, MeshWalStore, OptimisticLockError
from sieve_mesh_query.mesh_vocab_vault import MeshVocabVaultService, VocabVaultError


class TestMeshVocabVault(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "vocab_test.sqlite3"
        self.policies_path = Path(__file__).resolve().parents[1] / "configs" / "corrosion_policies.json"
        self.hub = ConfigInvalidationHub()
        self.store = MeshWalStore(db_path=self.db_path, hub=self.hub)
        self.vault = MeshVocabVaultService(store=self.store, policies_path=self.policies_path)

    def test_wal_mode_enabled_and_seed_edition_v1_active(self) -> None:
        status = self.store.storage_status()
        self.assertEqual(status["journal_mode"], "wal")
        self.assertFalse(status["memory_fallback"])
        ed = self.vault.current_edition()
        self.assertEqual(ed.version, 1)
        self.assertTrue(ed.is_active)
        self.assertEqual(len(ed.config_hash), 64)

    def test_publish_increments_version_and_notifies_hub(self) -> None:
        events: list[tuple[str, int]] = []
        self.hub.register("probe", lambda h, v: events.append((h, v)))
        v1 = self.vault.current_edition()
        new_payload = dict(v1.payload)
        new_payload["corrosion_rules"] = [
            {
                "rule_id": "POL-R2",
                "category": "acid_ban",
                "priority": 400,
                "medium": "hydrochloric_acid",
                "blocked_alloys": ["SUS316L"],
                "max_ph": 2.5,
                "window_start_utc": "2026-01-01T00:00:00Z",
                "window_end_utc": "2027-01-01T00:00:00Z",
                "action": "BLOCK",
                "reason": "Updated r2 acid rule",
            }
        ]
        res = self.vault.publish("vocab-r2", new_payload, expected_version=1, author="metallurgy")
        self.assertEqual(res.action, "PUBLISH")
        self.assertEqual(res.edition.version, 2)
        self.assertNotEqual(res.edition.config_hash, v1.config_hash)
        self.assertIn("probe", res.invalidated_modules)
        self.assertEqual(events[-1], (res.edition.config_hash, 2))

    def test_stale_expected_version_raises_optimistic_lock_error(self) -> None:
        v1 = self.vault.current_edition()
        self.vault.publish("vocab-r2", v1.payload, expected_version=1)
        with self.assertRaises(OptimisticLockError) as ctx:
            self.vault.publish("vocab-stale", v1.payload, expected_version=1)
        self.assertEqual(ctx.exception.code, "STALE_VERSION_CONFLICT")
        self.assertEqual(ctx.exception.actual_version, 2)
        self.assertEqual(self.vault.current_edition().version, 2)

    def test_rollback_restores_exact_prior_config_hash(self) -> None:
        v1 = self.vault.current_edition()
        p2 = dict(v1.payload)
        p2["synonym_edges"] = []
        res_pub = self.vault.publish("vocab-r2", p2, expected_version=1)
        self.assertEqual(res_pub.edition.version, 2)

        res_rb = self.vault.rollback(target_version=1, expected_version=2)
        self.assertEqual(res_rb.action, "ROLLBACK")
        self.assertEqual(res_rb.edition.version, 1)
        self.assertEqual(res_rb.edition.config_hash, v1.config_hash)
        self.assertEqual(self.vault.current_edition().version, 1)

    def test_invalid_rollback_or_empty_alloys_raises_vocab_error(self) -> None:
        with self.assertRaises(VocabVaultError):
            self.vault.rollback(target_version=1, expected_version=1)
        with self.assertRaises(VocabVaultError):
            self.vault.rollback(target_version=99, expected_version=1)
        with self.assertRaises(VocabVaultError):
            self.vault.publish("bad", {"alloy_grades": {}}, expected_version=1)

    def test_readonly_parent_blocker_falls_back_to_memory_wal_even_as_root(self) -> None:
        blocker_file = Path(self.tmp.name) / "file_not_dir"
        blocker_file.write_text("blocker", encoding="utf-8")
        bad_db_path = blocker_file / "nested.sqlite3"
        fallback_store = MeshWalStore(db_path=bad_db_path)
        fallback_vault = MeshVocabVaultService(store=fallback_store, policies_path=self.policies_path)
        status = fallback_store.storage_status()
        self.assertTrue(status["memory_fallback"])
        self.assertIsNotNone(status["fallback_reason"])
        self.assertEqual(fallback_vault.current_edition().version, 1)


if __name__ == "__main__":
    unittest.main()
