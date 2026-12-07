"""Acceptance tests for procurement usability marking and withdrawal-impact adjudication.

Covers the requested invariants:
* receipt query marks which correction results remain usable for procurement;
* precise per-receipt disable scope when an edition withdraws a corrosion usage
  while alias text/edges look unchanged;
* alias recall and corrosion arbitration pin the same dictionary edition;
* rollback never auto-recovers receipts suspended by a withdrawal;
* review retries are idempotent and never archive additional receipts.
"""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from sieve_mesh_query.cli import main as cli_main
from sieve_mesh_query.core import PersistencePaths, canonical_config_hash
from sieve_mesh_query.core.mesh_wal_store import OptimisticLockError
from sieve_mesh_query.procurement_review.contracts import (
    STATE_BLOCKED_NOT_PURCHASABLE,
    STATE_PURCHASE_READY,
    STATE_REVIEW_CLEARED,
    STATE_REVIEW_UPHELD,
    STATE_SUSPENDED_WITHDRAWN_BASIS,
)
from sieve_mesh_query.server import SieveEngineRuntime, create_http_server


ROOT = Path(__file__).resolve().parents[1]
SEED = json.loads((ROOT / "sample_data" / "corrosion_vocab_seed.json").read_text(encoding="utf-8"))
WITHDRAWAL_PAYLOAD = SEED["next_edition"]


class ProcurementStoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = PersistencePaths(
            db_path=Path(self.tmp.name) / "proc.sqlite3",
            standards_path=ROOT / "configs" / "sieve_standards.json",
            policies_path=ROOT / "configs" / "corrosion_policies.json",
            export_dir=Path(self.tmp.name) / "exports",
        )
        self.rt = SieveEngineRuntime(paths=self.paths)

    def normalize(self, query_id: str, raw_query: str, medium: str = "inert_powder", **extra):
        payload = {
            "query_id": query_id,
            "raw_query": raw_query,
            "medium": medium,
            "eval_timestamp_utc": "2026-09-15T08:30:00Z",
            "ph": 1.2 if medium == "hydrochloric_acid" else 7.0,
            **extra,
        }
        return self.rt.normalize_query(payload)

    def publish_withdrawal(self, expected_version: int = 1) -> dict:
        return self.rt.publish_vocab(
            {
                "edition_tag": WITHDRAWAL_PAYLOAD["edition_tag"],
                "expected_version": expected_version,
                "payload": WITHDRAWAL_PAYLOAD,
            }
        )

    def receipts_by_query(self) -> dict[str, dict]:
        data = self.rt.query_receipts(limit=200)
        return {r["query_id"]: r for r in data["receipts"]}, data

    def test_receipt_query_marks_procurement_usability_and_scopes_disable_precisely(self) -> None:
        acid = self.normalize(
            "Q-ACID-316L", "200目 SUS316L 平纹编织", medium="hydrochloric_acid"
        )
        inert = self.normalize("Q-INERT-316L", "200目 SUS316L 平纹编织")
        blocked_304 = self.normalize(
            "Q-ACID-304", "200目 SUS304 平纹编织", medium="hydrochloric_acid"
        )
        self.assertEqual(acid["status"], "NORMALIZED")
        self.assertEqual(inert["status"], "NORMALIZED")
        self.assertEqual(blocked_304["status"], "BLOCKED")

        # Every archive response already carries the procurement mark and snapshot proof.
        for outcome in (acid, inert, blocked_304):
            self.assertTrue(outcome["edition_snapshot_consistent"])
            self.assertIn("procurement", outcome)
            self.assertEqual(
                outcome["receipt"]["policy_decision"]["config_hash"], outcome["config_hash"]
            )

        pub = self.publish_withdrawal()
        self.assertEqual(pub["edition"]["version"], 2)
        impact = pub["impact_adjudication"]
        # Only the SUS316L hydrochloric-acid order relied on the withdrawn usage.
        self.assertEqual(impact["affected_count"], 1)
        acid_rid = acid["receipt"]["receipt_id"]
        self.assertEqual(impact["affected_receipt_ids"], [acid_rid])
        change_types = {(c["change_type"], c.get("rule_id")) for c in impact["withdrawal_changes"]}
        self.assertIn(("BLOCKED_ALLOY_ADDED", "POL-ACID-01"), change_types)
        added = next(
            c for c in impact["withdrawal_changes"]
            if c["change_type"] == "BLOCKED_ALLOY_ADDED" and c["rule_id"] == "POL-ACID-01"
        )
        self.assertIn("SUS316L", added["added_alloys"])

        by_query, listing = self.receipts_by_query()
        acid_mark = by_query["Q-ACID-316L"]["procurement"]
        self.assertEqual(acid_mark["procurement_state"], STATE_SUSPENDED_WITHDRAWN_BASIS)
        self.assertFalse(acid_mark["usable_for_procurement"])
        self.assertIn("CORROSION_USAGE_WITHDRAWN", acid_mark["reason_codes"])
        self.assertIn("WITHDRAWN_RULE:POL-ACID-01", acid_mark["reason_codes"])
        self.assertEqual(acid_mark["adjudicated_vocab_version"], 2)
        # The receipt's frozen origin basis was the v1 default allowance.
        self.assertEqual(acid_mark["origin_vocab_version"], 1)
        self.assertEqual(acid_mark["origin_policy"]["winning_rule_id"], "POL-DEF-00")
        self.assertEqual(acid_mark["adjudicated_policy"]["winning_rule_id"], "POL-ACID-01")

        inert_mark = by_query["Q-INERT-316L"]["procurement"]
        self.assertEqual(inert_mark["procurement_state"], STATE_PURCHASE_READY)
        self.assertTrue(inert_mark["usable_for_procurement"])

        blocked_mark = by_query["Q-ACID-304"]["procurement"]
        self.assertEqual(blocked_mark["procurement_state"], STATE_BLOCKED_NOT_PURCHASABLE)
        self.assertFalse(blocked_mark["usable_for_procurement"])

        summary = listing["procurement_summary"]
        self.assertEqual(summary["total_receipts"], 3)
        self.assertEqual(summary["usable_count"], 1)
        self.assertEqual(summary["suspended_count"], 1)

        usable = self.rt.query_receipts(procurement_usable=True, limit=200)
        self.assertEqual({r["query_id"] for r in usable["receipts"]}, {"Q-INERT-316L"})
        suspended = self.rt.query_receipts(
            procurement_state=STATE_SUSPENDED_WITHDRAWN_BASIS, limit=200
        )
        self.assertEqual({r["query_id"] for r in suspended["receipts"]}, {"Q-ACID-316L"})
        not_usable = self.rt.query_receipts(procurement_usable=False, limit=200)
        self.assertEqual(
            {r["query_id"] for r in not_usable["receipts"]}, {"Q-ACID-316L", "Q-ACID-304"}
        )

    def test_unchanged_alias_text_still_detected_when_corrosion_basis_withdrawn(self) -> None:
        # Both orders use the alias form "316L"; the synonym edges are identical across
        # editions, so the stored rewrite trees look the same -- only the exposure medium
        # decides whether the withdrawn corrosion usage was the procurement basis.
        acid_alias = self.normalize(
            "Q-ALIAS-ACID", "200目 316L 平纹编织", medium="hydrochloric_acid"
        )
        inert_alias = self.normalize("Q-ALIAS-INERT", "200目 316L 平纹编织")
        self.assertEqual(acid_alias["policy_decision"]["alloy"], "SUS316L")
        self.assertEqual(acid_alias["receipt"]["evaluation_context"]["canonical_alloy"], "SUS316L")
        self.assertEqual(
            acid_alias["rewrite_tree"]["config_hash"], acid_alias["config_hash"]
        )

        pub = self.publish_withdrawal()
        self.assertEqual(pub["impact_adjudication"]["affected_count"], 1)
        by_query, _ = self.receipts_by_query()
        self.assertEqual(
            by_query["Q-ALIAS-ACID"]["procurement"]["procurement_state"],
            STATE_SUSPENDED_WITHDRAWN_BASIS,
        )
        self.assertTrue(by_query["Q-ALIAS-INERT"]["procurement"]["usable_for_procurement"])
        # The alias recall evidence inside the acid receipt is still bound to v1.
        acid_receipt = by_query["Q-ALIAS-ACID"]
        self.assertEqual(acid_receipt["vocab_version"], 1)
        self.assertEqual(acid_receipt["rewrite_tree"]["config_hash"], acid_receipt["config_hash"])

    def test_rollback_does_not_auto_recover_withdrawal_suspended_receipt(self) -> None:
        acid = self.normalize("Q-STICKY", "200目 SUS316L 平纹编织", medium="hydrochloric_acid")
        self.normalize("Q-OTHER", "200目 SUS316L 平纹编织")
        acid_rid = acid["receipt"]["receipt_id"]

        pub = self.publish_withdrawal()
        self.assertEqual(pub["impact_adjudication"]["affected_count"], 1)

        rb = self.rt.rollback_vocab({"target_version": 1, "expected_version": 2})
        self.assertEqual(rb["edition"]["version"], 1)
        self.assertEqual(rb["procurement_summary"]["state_counts"][STATE_SUSPENDED_WITHDRAWN_BASIS], 1)

        by_query, _ = self.receipts_by_query()
        mark = by_query["Q-STICKY"]["procurement"]
        self.assertEqual(mark["procurement_state"], STATE_SUSPENDED_WITHDRAWN_BASIS)
        self.assertFalse(mark["usable_for_procurement"])
        # The persisted sticky verdict is still served directly from the state table.
        stored = self.rt.procurement.get_verdict(acid_rid)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.procurement_state, STATE_SUSPENDED_WITHDRAWN_BASIS)

        # An explicit human clearance is the only path that makes it purchasable again.
        cleared = self.rt.review_procurement(
            {"receipt_id": acid_rid, "review_key": "REV-CLEAR-01", "decision": "CLEAR",
             "reviewer": "procurement-lead", "note": "alternative grade confirmed"}
        )
        self.assertFalse(cleared["replayed"])
        self.assertEqual(cleared["verdict"]["procurement_state"], STATE_REVIEW_CLEARED)
        self.assertTrue(cleared["verdict"]["usable_for_procurement"])
        by_query2, _ = self.receipts_by_query()
        self.assertEqual(by_query2["Q-STICKY"]["procurement"]["procurement_state"], STATE_REVIEW_CLEARED)
        self.assertTrue(by_query2["Q-STICKY"]["procurement"]["usable_for_procurement"])

    def test_same_review_retry_is_idempotent_and_creates_no_receipts(self) -> None:
        acid = self.normalize("Q-REVIEW", "200目 SUS316L 平纹编织", medium="hydrochloric_acid")
        rid = acid["receipt"]["receipt_id"]
        self.publish_withdrawal()
        count_before = self.rt.receipt_box.receipt_count()
        self.assertEqual(count_before, 1)

        first = self.rt.review_procurement(
            {"receipt_id": rid, "review_key": "REV-IDEM-1", "decision": "UPHOLD",
             "reviewer": "buyer", "note": "hold purchase"}
        )
        second = self.rt.review_procurement(
            {"receipt_id": rid, "review_key": "REV-IDEM-1", "decision": "UPHOLD",
             "reviewer": "buyer", "note": "hold purchase"}
        )
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["review_id"], second["review_id"])
        self.assertEqual(first["verdict"], second["verdict"])
        self.assertEqual(second["verdict"]["procurement_state"], STATE_REVIEW_UPHELD)
        self.assertEqual(self.rt.receipt_box.receipt_count(), count_before)
        reviews = self.rt.procurement.list_reviews(receipt_id=rid)
        self.assertEqual(len(reviews), 1)

        # A retry with no client key but identical request body derives the same key.
        auto_first = self.rt.review_procurement(
            {"receipt_id": rid, "decision": "RECHECK", "note": "retry-note"}
        )
        auto_second = self.rt.review_procurement(
            {"receipt_id": rid, "decision": "RECHECK", "note": "retry-note"}
        )
        self.assertFalse(auto_first["replayed"])
        self.assertTrue(auto_second["replayed"])
        self.assertEqual(auto_first["review_id"], auto_second["review_id"])
        self.assertEqual(self.rt.receipt_box.receipt_count(), count_before)

        # Unknown receipt is a domain error, not a crash or phantom receipt.
        with self.assertRaises(Exception) as ctx:
            self.rt.review_procurement({"receipt_id": "RCPT-DOES-NOT-EXIST", "decision": "CLEAR"})
        self.assertEqual(getattr(ctx.exception, "code", None), "RECEIPT_NOT_FOUND")

    def test_archive_idempotency_key_dedupes_retry_receipts(self) -> None:
        first = self.rt.normalize_query(
            {"query_id": "Q-IDEM", "raw_query": "200目 SUS316L 平纹编织",
             "idempotency_key": "RECHECK-BATCH-7"}
        )
        second = self.rt.normalize_query(
            {"query_id": "Q-IDEM", "raw_query": "200目 SUS316L 平纹编织",
             "idempotency_key": "RECHECK-BATCH-7"}
        )
        self.assertEqual(first["receipt"]["receipt_id"], second["receipt"]["receipt_id"])
        self.assertTrue(second["receipt"]["deduped"])
        self.assertEqual(self.rt.receipt_box.receipt_count(), 1)

    def test_concurrent_publish_churn_keeps_each_receipt_on_one_edition(self) -> None:
        errors: list[BaseException] = []
        outcomes: list[dict] = []
        v1_payload = json.loads((ROOT / "configs" / "corrosion_policies.json").read_text(encoding="utf-8"))

        def normalize_worker(index: int) -> None:
            try:
                for step in range(6):
                    result = self.rt.normalize_query({
                        "query_id": f"Q-CONC-{index}-{step}",
                        "raw_query": "200目 SUS316L 平纹编织",
                        "medium": "hydrochloric_acid",
                        "ph": 1.2,
                    })
                    outcomes.append(result)
                    self.assertTrue(result["edition_snapshot_consistent"])
                    self.assertEqual(result["rewrite_tree"]["config_hash"], result["config_hash"])
                    self.assertEqual(result["policy_decision"]["config_hash"], result["config_hash"])
                    self.assertEqual(result["receipt"]["config_hash"], result["config_hash"])
                    self.assertEqual(result["receipt"]["vocab_version"], result["vocab_version"])
            except BaseException as exc:  # pragma: no cover - surfaced via assertion below
                errors.append(exc)

        def churn_worker() -> None:
            try:
                for k in range(12):
                    current = self.rt.vault.current_edition().version
                    payload = WITHDRAWAL_PAYLOAD if k % 2 == 0 else v1_payload
                    try:
                        self.rt.publish_vocab({
                            "edition_tag": f"conc-churn-{k}",
                            "expected_version": current,
                            "payload": payload,
                        })
                    except OptimisticLockError:
                        pass
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=normalize_worker, args=(i,)) for i in range(4)]
        churn = threading.Thread(target=churn_worker)
        for t in threads:
            t.start()
        churn.start()
        for t in threads:
            t.join(timeout=30)
        churn.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), 24)
        # Every bound edition is immutable and its canonical payload hash matches the receipt.
        for result in outcomes:
            edition = self.rt.vault.get_edition(result["receipt"]["vocab_version"])
            self.assertEqual(canonical_config_hash(edition.payload), result["receipt"]["config_hash"])

    def test_legacy_receipt_schema_migrates_and_evidence_gap_goes_to_review(self) -> None:
        legacy_db = Path(self.tmp.name) / "legacy.sqlite3"
        conn = sqlite3.connect(str(legacy_db))
        conn.execute(
            """
            CREATE TABLE sieve_receipts (
                receipt_id TEXT PRIMARY KEY, query_id TEXT NOT NULL, raw_query TEXT NOT NULL,
                config_hash TEXT NOT NULL, vocab_version INTEGER NOT NULL, status TEXT NOT NULL,
                block_codes_json TEXT NOT NULL, rewrite_tree_json TEXT NOT NULL,
                calibration_json TEXT NOT NULL, created_at_utc TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO sieve_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "RCPT-LEGACY-0001", "Q-LEGACY", "200目 SUS316L", "old-hash", 1,
                "NORMALIZED", "[]", "{}", "{}", "2026-11-01T00:00:00Z",
            ),
        )
        conn.commit()
        conn.close()

        legacy_paths = PersistencePaths(
            db_path=legacy_db,
            standards_path=ROOT / "configs" / "sieve_standards.json",
            policies_path=ROOT / "configs" / "corrosion_policies.json",
            export_dir=Path(self.tmp.name) / "legacy-exports",
        )
        rt = SieveEngineRuntime(paths=legacy_paths)
        listing = rt.query_receipts(limit=50)
        self.assertEqual([r["receipt_id"] for r in listing["receipts"]], ["RCPT-LEGACY-0001"])

        report = rt.adjudicate_procurement({})
        legacy_verdict = next(v for v in report["verdicts"] if v["receipt_id"] == "RCPT-LEGACY-0001")
        self.assertEqual(legacy_verdict["procurement_state"], "REVIEW_REQUIRED")
        self.assertFalse(legacy_verdict["usable_for_procurement"])
        self.assertIn("EVIDENCE_INCOMPLETE", legacy_verdict["reason_codes"])


class ProcurementHttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = ROOT
        self.paths = PersistencePaths(
            db_path=Path(self.tmp.name) / "http_proc.sqlite3",
            standards_path=ROOT / "configs" / "sieve_standards.json",
            policies_path=ROOT / "configs" / "corrosion_policies.json",
            export_dir=Path(self.tmp.name) / "exports",
        )
        self.rt = SieveEngineRuntime(paths=self.paths)
        self.httpd, _ = create_http_server(host="127.0.0.1", port=0, runtime=self.rt)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))

    def call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_http_receipts_marks_adjudicate_review_retry_and_export(self) -> None:
        status, norm = self.call("POST", "/api/sieve/normalize", {
            "query_id": "HTTP-PROC-1",
            "raw_query": "200目 SUS316L 平纹编织",
            "medium": "hydrochloric_acid",
            "ph": 1.2,
        })
        self.assertEqual(status, 200)
        rid = norm["receipt"]["receipt_id"]
        self.assertIn("procurement", norm)

        status, pub = self.call("POST", "/api/sieve/vocab/publish", {
            "edition_tag": WITHDRAWAL_PAYLOAD["edition_tag"],
            "expected_version": 1,
            "payload": WITHDRAWAL_PAYLOAD,
        })
        self.assertEqual(status, 200)
        self.assertEqual(pub["impact_adjudication"]["affected_count"], 1)

        status, data = self.call("GET", "/api/sieve/receipts?procurement_state=SUSPENDED_WITHDRAWN_BASIS")
        self.assertEqual(status, 200)
        self.assertEqual([r["receipt_id"] for r in data["receipts"]], [rid])
        self.assertTrue(data["procurement_summary"]["suspended_count"] >= 1)

        status, review = self.call("POST", f"/api/sieve/receipts/{rid}/review", {
            "review_key": "HTTP-REV-KEY-1", "decision": "UPHOLD", "reviewer": "http-buyer",
        })
        self.assertEqual(status, 200)
        self.assertFalse(review["replayed"])
        self.assertEqual(review["verdict"]["procurement_state"], STATE_REVIEW_UPHELD)

        status, retry = self.call("POST", f"/api/sieve/receipts/{rid}/review", {
            "review_key": "HTTP-REV-KEY-1", "decision": "UPHOLD",
        })
        self.assertEqual(status, 200)
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["review_id"], review["review_id"])

        status, reviews = self.call("GET", f"/api/sieve/procurement/reviews?receipt_id={rid}")
        self.assertEqual(status, 200)
        self.assertEqual(reviews["count"], 1)

        status, exported = self.call("GET", "/api/sieve/receipts?export=true")
        self.assertEqual(status, 200)
        self.assertTrue(exported["export"]["persisted"])
        export_file = self.paths.export_dir / "receipts_export.json"
        payload = json.loads(export_file.read_text(encoding="utf-8"))
        exported_receipt = next(r for r in payload["receipts"] if r["receipt_id"] == rid)
        self.assertEqual(exported_receipt["procurement"]["review_id"], review["review_id"])
        self.assertIn("procurement_summary", payload)

        status, bad = self.call("POST", "/api/sieve/receipts/review", {"receipt_id": "MISSING"})
        self.assertEqual(status, 400)
        self.assertEqual(bad["error"]["code"], "RECEIPT_NOT_FOUND")


class ProcurementCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "cli_proc.sqlite3"

    def test_cli_adjudicate_and_review_retry(self) -> None:
        buf_norm = io.StringIO()
        with redirect_stdout(buf_norm):
            rc_norm = cli_main([
                "--db-path", str(self.db), "normalize",
                "--query", "200目 SUS316L 平纹编织", "--query-id", "Q-CLI-PROC",
                "--medium", "hydrochloric_acid", "--ph", "1.2",
            ])
        self.assertEqual(rc_norm, 0)
        norm_out = json.loads(buf_norm.getvalue())
        rid = norm_out["receipt"]["receipt_id"]

        with redirect_stdout(io.StringIO()):
            rc_pub = cli_main([
                "--db-path", str(self.db), "publish",
                "--edition-tag", WITHDRAWAL_PAYLOAD["edition_tag"],
                "--expected-version", "1",
                "--payload-file", str(ROOT / "sample_data" / "corrosion_vocab_seed.json"),
            ])
        self.assertEqual(rc_pub, 0)

        buf_adj = io.StringIO()
        with redirect_stdout(buf_adj):
            rc_adj = cli_main(["--db-path", str(self.db), "adjudicate"])
        self.assertEqual(rc_adj, 0)
        adj_out = json.loads(buf_adj.getvalue())
        self.assertEqual(adj_out["affected_count"], 1)
        self.assertIn(rid, adj_out["affected_receipt_ids"])

        def run_review() -> dict:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main([
                    "--db-path", str(self.db), "review", "--receipt-id", rid,
                    "--review-key", "CLI-REV-1", "--decision", "CLEAR",
                    "--reviewer", "cli-lead", "--note", "cli verified",
                ])
            self.assertEqual(rc, 0)
            return json.loads(buf.getvalue())

        first = run_review()
        second = run_review()
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["review_id"], second["review_id"])

        buf_rcpts = io.StringIO()
        with redirect_stdout(buf_rcpts):
            rc_rcpts = cli_main([
                "--db-path", str(self.db), "receipts",
                "--procurement-state", STATE_REVIEW_CLEARED, "--limit", "50",
            ])
        self.assertEqual(rc_rcpts, 0)
        rcpts_out = json.loads(buf_rcpts.getvalue())
        self.assertEqual([r["query_id"] for r in rcpts_out["receipts"]], ["Q-CLI-PROC"])
        self.assertTrue(rcpts_out["receipts"][0]["procurement"]["usable_for_procurement"])


if __name__ == "__main__":
    unittest.main()
