"""Standard-library ThreadingHTTPServer and unified runtime orchestrating all 7 modules."""

from __future__ import annotations

import json
import os
import signal
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from sieve_mesh_query.aperture_conv import ApertureConversionError, ApertureConversionService
from sieve_mesh_query.core.mesh_wal_store import (
    ConfigInvalidationHub,
    MeshWalStore,
    OptimisticLockError,
    PersistencePaths,
    default_paths_from_env,
)
from sieve_mesh_query.corrode_policy_gate import (
    AlloyExposureRequest,
    CorrodePolicyGateService,
    CorrosionPolicyError,
)
from sieve_mesh_query.mesh_token_parse import MeshTokenParserService, TokenParseError
from sieve_mesh_query.mesh_vocab_vault import MeshVocabVaultService, VocabVaultError
from sieve_mesh_query.sieve_prob_cal import CalibrationError, SieveProbCalService
from sieve_mesh_query.sieve_receipt_box import ReceiptArchiveError, SieveReceiptBoxService
from sieve_mesh_query.wire_alias_dag import AliasGraphError, WireAliasDagService

ROUTES_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Liveness, WAL mode, and active dictionary config_hash"},
    {"method": "GET", "path": "/routes", "summary": "Catalog of available HTTP endpoints"},
    {"method": "POST", "path": "/api/sieve/normalize", "summary": "Parse, convert, rewrite, gate, calibrate, and archive query"},
    {"method": "POST", "path": "/api/sieve/vocab/publish", "summary": "Optimistic-locked dictionary publish + downstream cache invalidation"},
    {"method": "POST", "path": "/api/sieve/vocab/rollback", "summary": "Optimistic-locked dictionary rollback + downstream cache invalidation"},
    {"method": "GET", "path": "/api/sieve/receipts", "summary": "Query or export config_hash-bound rewrite & block receipts"},
]


class SieveEngineRuntime:
    """Cohesive runtime wiring the 7 independent business subpackages over SQLite WAL."""

    def __init__(self, paths: PersistencePaths | None = None) -> None:
        self.paths = paths or default_paths_from_env()
        self.hub = ConfigInvalidationHub()
        self.store = MeshWalStore(db_path=self.paths.db_path, hub=self.hub)
        self.vault = MeshVocabVaultService(store=self.store, policies_path=self.paths.policies_path)
        self.parser = MeshTokenParserService()
        self.aperture = ApertureConversionService(standards_path=self.paths.standards_path)
        self.alias_dag = WireAliasDagService(vault=self.vault, aperture_service=self.aperture)
        self.policy_gate = CorrodePolicyGateService(vault=self.vault)
        self.prob_cal = SieveProbCalService(standards_path=self.paths.standards_path)
        self.receipt_box = SieveReceiptBoxService(store=self.store, vault=self.vault)

        # Register downstream caches for automatic invalidation on publish/rollback.
        self.hub.register("wire_alias_dag", self.alias_dag.on_config_invalidated)
        self.hub.register("corrode_policy_gate", self.policy_gate.on_config_invalidated)
        self.hub.register("sieve_receipt_box", self.receipt_box.on_config_invalidated)

    def health_snapshot(self) -> dict[str, Any]:
        edition = self.vault.current_edition()
        return {
            "status": "ok",
            "active_version": edition.version,
            "edition_tag": edition.edition_tag,
            "active_config_hash": edition.config_hash,
            "storage": self.store.storage_status(),
            "caches": {
                "wire_alias_dag": self.alias_dag.cache_stats(),
                "corrode_policy_gate": self.policy_gate.cache_stats(),
                "sieve_receipt_box": self.receipt_box.cache_stats(),
            },
        }

    def normalize_query(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise TokenParseError("INVALID_PAYLOAD", "Request body must be a JSON object")
        raw_query = payload.get("raw_query")
        if not isinstance(raw_query, str) or not raw_query.strip():
            raise TokenParseError("MISSING_RAW_QUERY", "Field 'raw_query' must be a non-empty string")

        query_id = str(payload.get("query_id") or "Q-ANON")
        medium = str(payload.get("medium") or "inert_powder")
        eval_ts = str(payload.get("eval_timestamp_utc") or "2026-09-15T08:30:00Z")
        temp_c = float(payload.get("temp_c", 25.0))
        chloride_ppm = float(payload.get("chloride_ppm", 0.0))
        ph = float(payload.get("ph", 7.0))
        requested_substitute = payload.get("requested_substitute")
        if requested_substitute is not None:
            requested_substitute = str(requested_substitute)

        parsed = self.parser.parse(raw_query)

        mesh_val = parsed.mesh_counts[0] if parsed.mesh_counts else None
        ap_val = parsed.apertures_um[0] if parsed.apertures_um else None
        weave_val = parsed.weaves[0] if parsed.weaves else "plain_weave"
        aperture_spec = (
            self.aperture.convert(mesh_count=mesh_val, aperture_um=ap_val, weave_pattern=weave_val)
            if (mesh_val is not None or ap_val is not None)
            else None
        )

        source_terms = list(dict.fromkeys(list(parsed.alloys) + list(parsed.weaves)))
        if not source_terms:
            source_terms = [tok.canonical_text for tok in parsed.tokens[:2]]

        rewrite_tree = self.alias_dag.rewrite_terms(
            source_terms=source_terms,
            requested_substitute=requested_substitute,
            mesh_count=float(aperture_spec.tyler_mesh) if aperture_spec is not None else 200.0,
        )

        target_alloy = parsed.alloys[0] if parsed.alloys else "SUS304"
        policy_decision = self.policy_gate.evaluate(
            AlloyExposureRequest(
                alloy=target_alloy,
                medium=medium,
                eval_timestamp_utc=eval_ts,
                temp_c=temp_c,
                chloride_ppm=chloride_ppm,
                ph=ph,
            )
        )

        raw_logits = payload.get("candidate_logits")
        if raw_logits is None:
            raw_logits = [max(0.5, 3.6 - 0.8 * i) for i in range(max(2, len(rewrite_tree.canonical_branches)))]
        if not isinstance(raw_logits, list):
            raise CalibrationError("INVALID_LOGITS_TYPE", "candidate_logits must be a list of numbers")

        calibration = self.prob_cal.calibrate(
            candidate_logits=raw_logits,
            domain_token_ratio=parsed.domain_token_ratio,
        )

        edition = self.vault.current_edition()
        receipt = self.receipt_box.archive_evaluation(
            query_id=query_id,
            raw_query=raw_query,
            rewrite_tree=rewrite_tree,
            policy_decision=policy_decision,
            calibration=calibration,
            vocab_version=edition.version,
            config_hash=edition.config_hash,
        )

        return {
            "query_id": query_id,
            "status": receipt.status,
            "vocab_version": edition.version,
            "config_hash": edition.config_hash,
            "parsed": parsed.as_dict(),
            "aperture_spec": None if aperture_spec is None else aperture_spec.as_dict(),
            "rewrite_tree": rewrite_tree.as_dict(),
            "policy_decision": policy_decision.as_dict(),
            "calibration": calibration.as_dict(),
            "receipt": receipt.as_dict(),
        }

    def publish_vocab(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise VocabVaultError("INVALID_PAYLOAD", "Request body must be a JSON object")
        edition_tag = payload.get("edition_tag")
        expected_version = payload.get("expected_version")
        vocab_payload = payload.get("payload")
        if not isinstance(edition_tag, str) or not edition_tag.strip():
            raise VocabVaultError("MISSING_EDITION_TAG", "Field 'edition_tag' must be a non-empty string")
        if not isinstance(expected_version, int) or isinstance(expected_version, bool):
            raise VocabVaultError("INVALID_EXPECTED_VERSION", "Field 'expected_version' must be an integer")
        if not isinstance(vocab_payload, dict):
            raise VocabVaultError("MISSING_VOCAB_PAYLOAD", "Field 'payload' must be a JSON object")

        res = self.vault.publish(
            edition_tag=edition_tag,
            payload=vocab_payload,
            expected_version=expected_version,
            author=str(payload.get("author") or "sieve-admin"),
            change_summary=str(payload.get("change_summary") or "Dictionary publish"),
        )
        return res.as_dict()

    def rollback_vocab(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise VocabVaultError("INVALID_PAYLOAD", "Request body must be a JSON object")
        target_version = payload.get("target_version")
        expected_version = payload.get("expected_version")
        if not isinstance(target_version, int) or isinstance(target_version, bool):
            raise VocabVaultError("INVALID_TARGET_VERSION", "Field 'target_version' must be an integer")
        if not isinstance(expected_version, int) or isinstance(expected_version, bool):
            raise VocabVaultError("INVALID_EXPECTED_VERSION", "Field 'expected_version' must be an integer")

        res = self.vault.rollback(target_version=target_version, expected_version=expected_version)
        return res.as_dict()

    def query_receipts(
        self,
        active_only: bool = False,
        status: str | None = None,
        limit: int = 100,
        export_path: Path | None = None,
    ) -> dict[str, Any]:
        rows, cache_hit = self.receipt_box.list_receipts(
            active_only=active_only,
            status=status,
            limit=limit,
        )
        edition = self.vault.current_edition()
        result: dict[str, Any] = {
            "active_version": edition.version,
            "active_config_hash": edition.config_hash,
            "active_only": active_only,
            "cache_hit": cache_hit,
            "count": len(rows),
            "receipts": [r.as_dict() for r in rows],
        }
        if export_path is not None:
            exp = self.receipt_box.export_receipts(target_path=export_path, active_only=active_only, limit=limit)
            result["export"] = exp.as_dict()
        return result


def make_http_handler(runtime: SieveEngineRuntime) -> type[BaseHTTPRequestHandler]:
    """Create a thread-safe HTTP request handler bound to runtime."""

    class SieveRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length_raw = self.headers.get("Content-Length")
            if length_raw is None:
                raise ValueError("MISSING_CONTENT_LENGTH: Content-Length header is required")
            try:
                length = int(length_raw)
            except ValueError as exc:
                raise ValueError("INVALID_CONTENT_LENGTH: Content-Length must be integer") from exc
            if length <= 0 or length > 2_000_000:
                raise ValueError("INVALID_BODY_LENGTH: Request body must be between 1 and 2000000 bytes")
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"MALFORMED_JSON: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("INVALID_JSON_ROOT: JSON body must be an object")
            return parsed

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/healthz":
                self._send_json(HTTPStatus.OK, runtime.health_snapshot())
                return
            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": ROUTES_CATALOG})
                return
            if path == "/api/sieve/receipts":
                qs = parse_qs(parsed.query)
                active_only = qs.get("active_only", ["false"])[0].lower() in {"1", "true", "yes"}
                status = qs.get("status", [None])[0]
                try:
                    limit = int(qs.get("limit", ["100"])[0])
                except ValueError:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": {"code": "INVALID_LIMIT", "message": "limit must be an integer"}},
                    )
                    return
                export_flag = qs.get("export", ["false"])[0].lower() in {"1", "true", "yes"}
                export_path = (runtime.paths.export_dir / "receipts_export.json") if export_flag else None
                try:
                    data = runtime.query_receipts(
                        active_only=active_only,
                        status=status,
                        limit=limit,
                        export_path=export_path,
                    )
                    self._send_json(HTTPStatus.OK, data)
                except ReceiptArchiveError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": {"code": exc.code, "message": str(exc)}},
                    )
                return
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": {"code": "ROUTE_NOT_FOUND", "message": f"Unknown GET route: {path}"}},
            )

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
            except ValueError as exc:
                msg = str(exc)
                code = msg.split(":", 1)[0] if ":" in msg else "BAD_REQUEST"
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": {"code": code, "message": msg}})
                return

            try:
                if path == "/api/sieve/normalize":
                    self._send_json(HTTPStatus.OK, runtime.normalize_query(body))
                    return
                if path == "/api/sieve/vocab/publish":
                    self._send_json(HTTPStatus.OK, runtime.publish_vocab(body))
                    return
                if path == "/api/sieve/vocab/rollback":
                    self._send_json(HTTPStatus.OK, runtime.rollback_vocab(body))
                    return
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": {"code": "ROUTE_NOT_FOUND", "message": f"Unknown POST route: {path}"}},
                )
            except OptimisticLockError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": {
                            "code": exc.code,
                            "message": str(exc),
                            "expected_version": exc.expected_version,
                            "actual_version": exc.actual_version,
                        }
                    },
                )
            except (
                TokenParseError,
                ApertureConversionError,
                AliasGraphError,
                CorrosionPolicyError,
                CalibrationError,
                VocabVaultError,
                ReceiptArchiveError,
                ValueError,
                TypeError,
            ) as exc:
                code = getattr(exc, "code", "DOMAIN_VALIDATION_ERROR")
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": {"code": code, "message": str(exc)}},
                )

    return SieveRequestHandler


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    runtime: SieveEngineRuntime | None = None,
) -> tuple[ThreadingHTTPServer, SieveEngineRuntime]:
    rt = runtime or SieveEngineRuntime()
    handler_cls = make_http_handler(rt)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    return httpd, rt


def main() -> int:
    host = os.environ.get("SMQ_HOST", "0.0.0.0")
    port = int(os.environ.get("SMQ_PORT", "8000"))
    httpd, rt = create_http_server(host=host, port=port)

    def _shutdown(_signum: int, _frame: Any) -> None:
        httpd.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    snap = rt.health_snapshot()
    print(
        json.dumps(
            {"event": "sieve_mesh_query_listening", "host": host, "port": port, "health": snap},
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
