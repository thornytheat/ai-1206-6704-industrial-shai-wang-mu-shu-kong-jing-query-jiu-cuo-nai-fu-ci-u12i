"""End-to-end integration tests across CLI, ThreadingHTTPServer, sample_data, and version propagation."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path

from sieve_mesh_query.cli import main as cli_main
from sieve_mesh_query.core import PersistencePaths
from sieve_mesh_query.server import SieveEngineRuntime, create_http_server


class TestEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(__file__).resolve().parents[1]
        self.paths = PersistencePaths(
            db_path=Path(self.tmp.name) / "e2e_sieve.sqlite3",
            standards_path=self.root / "configs" / "sieve_standards.json",
            policies_path=self.root / "configs" / "corrosion_policies.json",
            export_dir=Path(self.tmp.name) / "exports",
        )

    def _http_call(self, base_url: str, method: str, path: str, body: dict | bytes | None = None):
        data = None
        headers = {}
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_cross_module_config_hash_invalidation_on_publish_and_rollback(self) -> None:
        rt = SieveEngineRuntime(paths=self.paths)
        # Warm caches in wire_alias_dag, corrode_policy_gate, and sieve_receipt_box.
        first = rt.normalize_query({
            "query_id": "Q-PROP-1",
            "raw_query": "200目 SUS316L 平纹编织",
            "medium": "hydrochloric_acid",
            "ph": 1.2,
        })
        self.assertEqual(first["status"], "NORMALIZED")
        rt.query_receipts(active_only=True)
        self.assertIsNotNone(rt.alias_dag.cache_stats()["cached_hash"])
        self.assertIsNotNone(rt.policy_gate.cache_stats()["cached_hash"])
        self.assertIsNotNone(rt.receipt_box.cache_stats()["cached_hash"])

        seed = json.loads((self.root / "sample_data" / "corrosion_vocab_seed.json").read_text(encoding="utf-8"))
        pub = rt.publish_vocab({
            "edition_tag": seed["next_edition"]["edition_tag"],
            "expected_version": 1,
            "payload": seed["next_edition"],
        })
        self.assertEqual(pub["edition"]["version"], 2)
        self.assertEqual(set(pub["invalidated_modules"]), {"wire_alias_dag", "corrode_policy_gate", "sieve_receipt_box"})
        self.assertIsNone(rt.alias_dag.cache_stats()["cached_hash"])
        self.assertIsNone(rt.policy_gate.cache_stats()["cached_hash"])
        self.assertIsNone(rt.receipt_box.cache_stats()["cached_hash"])

        # Under v2, hydrochloric_acid now blocks SUS316L!
        second = rt.normalize_query({
            "query_id": "Q-PROP-2",
            "raw_query": "200目 SUS316L 平纹编织",
            "medium": "hydrochloric_acid",
            "ph": 1.2,
        })
        self.assertEqual(second["status"], "BLOCKED")
        self.assertFalse(second["policy_decision"]["allowed"])

        # Rollback back to v1 and confirm SUS316L is allowed again.
        rb = rt.rollback_vocab({"target_version": 1, "expected_version": 2})
        self.assertEqual(rb["edition"]["version"], 1)
        third = rt.normalize_query({
            "query_id": "Q-PROP-3",
            "raw_query": "200目 SUS316L 平纹编织",
            "medium": "hydrochloric_acid",
            "ph": 1.2,
        })
        self.assertEqual(third["status"], "NORMALIZED")

    def test_cli_demo_and_degraded_run_same_pipeline_on_sample_data(self) -> None:
        buf_demo = io.StringIO()
        with redirect_stdout(buf_demo):
            rc_demo = cli_main(["--db-path", str(self.paths.db_path), "demo"])
        self.assertEqual(rc_demo, 0)
        demo_out = json.loads(buf_demo.getvalue())
        self.assertEqual(demo_out["total_queries"], 3)
        self.assertEqual(demo_out["blocked_count"], 0)

        buf_deg = io.StringIO()
        with redirect_stdout(buf_deg):
            rc_deg = cli_main(["--db-path", str(self.paths.db_path), "degraded"])
        self.assertEqual(rc_deg, 0)
        deg_out = json.loads(buf_deg.getvalue())
        self.assertEqual(deg_out["total_queries"], 5)
        self.assertGreaterEqual(deg_out["blocked_count"], 3)
        # Verify Unicode degraded query preserved exact raw_slice & Decimal unity.
        unicode_case = next(r for r in deg_out["results"] if r["query_id"] == "Q-DEG-UNICODE-01")
        for tok in unicode_case["parsed"]["tokens"]:
            raw = unicode_case["parsed"]["raw_query"]
            self.assertEqual(raw[tok["char_start"]:tok["char_end"]], tok["raw_slice"])
        self.assertEqual(Decimal(unicode_case["calibration"]["decimal_sum"]), Decimal("1.000000"))

    def test_cli_normalize_publish_rollback_receipts_roundtrip(self) -> None:
        seed_file = self.root / "sample_data" / "corrosion_vocab_seed.json"
        export_file = Path(self.tmp.name) / "cli_receipts.json"

        with redirect_stdout(io.StringIO()):
            rc1 = cli_main([
                "--db-path", str(self.paths.db_path),
                "normalize", "--query", "200目 316L 平纹编织", "--query-id", "Q-CLI-99",
            ])
            rc2 = cli_main([
                "--db-path", str(self.paths.db_path),
                "publish", "--edition-tag", "cli-r2", "--expected-version", "1",
                "--payload-file", str(seed_file),
            ])
            rc3 = cli_main([
                "--db-path", str(self.paths.db_path),
                "rollback", "--target-version", "1", "--expected-version", "2",
            ])
        buf_rcpt = io.StringIO()
        with redirect_stdout(buf_rcpt):
            rc4 = cli_main([
                "--db-path", str(self.paths.db_path),
                "receipts", "--active-only", "--export-file", str(export_file),
            ])
        self.assertEqual((rc1, rc2, rc3, rc4), (0, 0, 0, 0))
        rcpt_out = json.loads(buf_rcpt.getvalue())
        self.assertEqual(rcpt_out["active_version"], 1)
        self.assertEqual(rcpt_out["count"], 1)
        self.assertTrue(export_file.is_file())

    def test_http_server_all_routes_roundtrip(self) -> None:
        rt = SieveEngineRuntime(paths=self.paths)
        httpd, _ = create_http_server(host="127.0.0.1", port=0, runtime=rt)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
        base = f"http://127.0.0.1:{port}"

        s_health, d_health = self._http_call(base, "GET", "/healthz")
        self.assertEqual(s_health, 200)
        self.assertEqual(d_health["status"], "ok")

        s_routes, d_routes = self._http_call(base, "GET", "/routes")
        self.assertEqual(s_routes, 200)
        self.assertEqual(len(d_routes["routes"]), 6)

        s_norm, d_norm = self._http_call(base, "POST", "/api/sieve/normalize", {
            "query_id": "HTTP-01",
            "raw_query": "200目 SUS316L 平纹编织",
            "requested_substitute": "dutch_twill",
        })
        self.assertEqual(s_norm, 200)
        self.assertEqual(d_norm["status"], "BLOCKED")

        seed = json.loads((self.root / "sample_data" / "corrosion_vocab_seed.json").read_text(encoding="utf-8"))
        s_pub, d_pub = self._http_call(base, "POST", "/api/sieve/vocab/publish", {
            "edition_tag": "http-r2",
            "expected_version": 1,
            "payload": seed["next_edition"],
        })
        self.assertEqual(s_pub, 200)
        self.assertEqual(d_pub["edition"]["version"], 2)

        s_rb, d_rb = self._http_call(base, "POST", "/api/sieve/vocab/rollback", {
            "target_version": 1,
            "expected_version": 2,
        })
        self.assertEqual(s_rb, 200)
        self.assertEqual(d_rb["edition"]["version"], 1)

        s_rcpt, d_rcpt = self._http_call(base, "GET", "/api/sieve/receipts?active_only=true&export=true")
        self.assertEqual(s_rcpt, 200)
        self.assertEqual(d_rcpt["count"], 1)
        self.assertTrue(d_rcpt["export"]["persisted"])

    def test_http_server_returns_400_on_malformed_and_409_on_stale_version(self) -> None:
        rt = SieveEngineRuntime(paths=self.paths)
        httpd, _ = create_http_server(host="127.0.0.1", port=0, runtime=rt)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
        base = f"http://127.0.0.1:{port}"

        s_bad_json, d_bad_json = self._http_call(base, "POST", "/api/sieve/normalize", b"{broken json")
        self.assertEqual(s_bad_json, 400)
        self.assertEqual(d_bad_json["error"]["code"], "MALFORMED_JSON")

        s_empty_q, d_empty_q = self._http_call(base, "POST", "/api/sieve/normalize", {"raw_query": "   "})
        self.assertEqual(s_empty_q, 400)
        self.assertEqual(d_empty_q["error"]["code"], "MISSING_RAW_QUERY")

        s_stale, d_stale = self._http_call(base, "POST", "/api/sieve/vocab/publish", {
            "edition_tag": "stale",
            "expected_version": 99,
            "payload": {"alloy_grades": {"SUS316L": {"rank": 40}}, "synonym_edges": [], "corrosion_rules": []},
        })
        self.assertEqual(s_stale, 409)
        self.assertEqual(d_stale["error"]["code"], "STALE_VERSION_CONFLICT")

    def test_batch_invariance_normal_and_dirty_queries_produce_identical_single_vs_batch(self) -> None:
        rt_single = SieveEngineRuntime(paths=self.paths)
        r_single = rt_single.normalize_query({
            "query_id": "Q-BI",
            "raw_query": "　２００目\u200b ＳＵＳ₃₁₆L　斜纹编织",
            "candidate_logits": [4.2, 2.9, 1.4, -0.5],
        })
        # Run in a batch with other queries on a fresh runtime.
        paths2 = PersistencePaths(
            db_path=Path(self.tmp.name) / "e2e_batch.sqlite3",
            standards_path=self.paths.standards_path,
            policies_path=self.paths.policies_path,
            export_dir=self.paths.export_dir,
        )
        rt_batch = SieveEngineRuntime(paths=paths2)
        rt_batch.normalize_query({"query_id": "Q-NOISE", "raw_query": "办公室A4打印纸", "candidate_logits": [0.1, 0.1]})
        r_batch = rt_batch.normalize_query({
            "query_id": "Q-BI",
            "raw_query": "　２００目\u200b ＳＵＳ₃₁₆L　斜纹编织",
            "candidate_logits": [4.2, 2.9, 1.4, -0.5],
        })
        self.assertEqual(r_single["aperture_spec"], r_batch["aperture_spec"])
        self.assertEqual(r_single["calibration"]["decimal_probs"], r_batch["calibration"]["decimal_probs"])
        self.assertEqual(r_single["rewrite_tree"]["canonical_branches"], r_batch["rewrite_tree"]["canonical_branches"])


if __name__ == "__main__":
    unittest.main()
