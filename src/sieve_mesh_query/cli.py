"""Command-line interface for sieve mesh query normalization and vocabulary governance."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sieve_mesh_query.core.mesh_wal_store import (
    OptimisticLockError,
    PersistencePaths,
    default_paths_from_env,
)
from sieve_mesh_query.server import SieveEngineRuntime


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _make_runtime(db_path: str | None = None) -> SieveEngineRuntime:
    base = default_paths_from_env()
    if db_path:
        base = PersistencePaths(
            db_path=Path(db_path),
            standards_path=base.standards_path,
            policies_path=base.policies_path,
            export_dir=base.export_dir,
        )
    return SieveEngineRuntime(paths=base)


def _run_batch_file(runtime: SieveEngineRuntime, sample_file: Path, key: str) -> dict[str, Any]:
    data = json.loads(sample_file.read_text(encoding="utf-8"))
    eval_ts = str(data.get("eval_timestamp_utc") or "2026-09-15T08:30:00Z")
    items = data.get(key, [])
    outcomes: list[dict[str, Any]] = []
    for item in items:
        req = dict(item)
        req.setdefault("eval_timestamp_utc", eval_ts)
        outcomes.append(runtime.normalize_query(req))
    blocked = sum(1 for o in outcomes if o["status"] == "BLOCKED")
    return {
        "batch_id": data.get("batch_id"),
        "sample_file": str(sample_file.name),
        "total_queries": len(outcomes),
        "blocked_count": blocked,
        "normalized_count": len(outcomes) - blocked,
        "health": runtime.health_snapshot(),
        "results": outcomes,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sieve-mesh-query",
        description="Industrial sieve mesh aperture normalization and corrosion vocabulary CLI",
    )
    parser.add_argument("--db-path", default=None, help="Override SQLite WAL database path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run standard powder screening batch queries")
    sub.add_parser("degraded", help="Run degraded Unicode/OOD/mismatch batch inputs")

    norm_p = sub.add_parser("normalize", help="Normalize a single sieve query")
    norm_p.add_argument("--query", required=True, help="Raw powder screening query")
    norm_p.add_argument("--query-id", default="Q-CLI-01")
    norm_p.add_argument("--medium", default="inert_powder")
    norm_p.add_argument("--temp-c", type=float, default=25.0)
    norm_p.add_argument("--chloride-ppm", type=float, default=0.0)
    norm_p.add_argument("--ph", type=float, default=7.0)
    norm_p.add_argument("--substitute", default=None)
    norm_p.add_argument("--eval-ts", default="2026-09-15T08:30:00Z")
    norm_p.add_argument("--logits", default=None, help="Comma-separated candidate logits")

    pub_p = sub.add_parser("publish", help="Publish a new vocabulary edition with optimistic lock")
    pub_p.add_argument("--edition-tag", required=True)
    pub_p.add_argument("--expected-version", type=int, required=True)
    pub_p.add_argument("--payload-file", required=True)
    pub_p.add_argument("--author", default="cli-operator")
    pub_p.add_argument("--summary", default="CLI dictionary publish")

    rb_p = sub.add_parser("rollback", help="Roll back active vocabulary edition")
    rb_p.add_argument("--target-version", type=int, required=True)
    rb_p.add_argument("--expected-version", type=int, required=True)

    rcpt_p = sub.add_parser("receipts", help="List or export archived rewrite/block receipts")
    rcpt_p.add_argument("--active-only", action="store_true")
    rcpt_p.add_argument("--status", default=None)
    rcpt_p.add_argument("--procurement-state", default=None,
                        help="Filter by procurement state (e.g. SUSPENDED_WITHDRAWN_BASIS)")
    rcpt_p.add_argument("--procurement-usable", choices=["true", "false"], default=None,
                        help="Filter by procurement usability mark")
    rcpt_p.add_argument("--limit", type=int, default=50)
    rcpt_p.add_argument("--export-file", default=None)

    adj_p = sub.add_parser("adjudicate", help="Adjudicate the precise withdrawal-impact disable scope")
    adj_p.add_argument("--target-version", type=int, default=None,
                       help="Candidate edition version (default: active edition)")
    adj_p.add_argument("--receipt-id", action="append", default=None,
                       help="Limit scan to one receipt id (repeatable)")

    rev_p = sub.add_parser("review", help="Submit or replay an idempotent procurement review")
    rev_p.add_argument("--receipt-id", required=True)
    rev_p.add_argument("--review-key", default=None, help="Idempotency key; retries with it return the same review")
    rev_p.add_argument("--decision", choices=["CLEAR", "UPHOLD", "RECHECK"], default="RECHECK")
    rev_p.add_argument("--reviewer", default="cli-operator")
    rev_p.add_argument("--note", default="")
    rev_p.add_argument("--target-version", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    runtime = _make_runtime(db_path=args.db_path)

    try:
        if args.command == "demo":
            sample = _project_root() / "sample_data" / "powder_queries_batch.json"
            out = _run_batch_file(runtime, sample, "queries")
        elif args.command == "degraded":
            sample = _project_root() / "sample_data" / "sieve_dirty_inputs.json"
            out = _run_batch_file(runtime, sample, "degraded_cases")
        elif args.command == "normalize":
            logits = (
                [float(x.strip()) for x in args.logits.split(",") if x.strip()]
                if args.logits
                else None
            )
            out = runtime.normalize_query(
                {
                    "query_id": args.query_id,
                    "raw_query": args.query,
                    "medium": args.medium,
                    "temp_c": args.temp_c,
                    "chloride_ppm": args.chloride_ppm,
                    "ph": args.ph,
                    "requested_substitute": args.substitute,
                    "eval_timestamp_utc": args.eval_ts,
                    "candidate_logits": logits,
                }
            )
        elif args.command == "publish":
            raw_json = json.loads(Path(args.payload_file).read_text(encoding="utf-8"))
            vocab_payload = raw_json.get("next_edition", raw_json)
            out = runtime.publish_vocab(
                {
                    "edition_tag": args.edition_tag,
                    "expected_version": args.expected_version,
                    "payload": vocab_payload,
                    "author": args.author,
                    "change_summary": args.summary,
                }
            )
        elif args.command == "rollback":
            out = runtime.rollback_vocab(
                {
                    "target_version": args.target_version,
                    "expected_version": args.expected_version,
                }
            )
        elif args.command == "receipts":
            export_path = Path(args.export_file) if args.export_file else None
            procurement_usable = None
            if args.procurement_usable is not None:
                procurement_usable = args.procurement_usable == "true"
            out = runtime.query_receipts(
                active_only=args.active_only,
                status=args.status,
                limit=args.limit,
                export_path=export_path,
                procurement_state=args.procurement_state,
                procurement_usable=procurement_usable,
            )
        elif args.command == "adjudicate":
            out = runtime.adjudicate_procurement(
                {
                    "target_version": args.target_version,
                    "receipt_ids": args.receipt_id,
                }
            )
        elif args.command == "review":
            out = runtime.review_procurement(
                {
                    "receipt_id": args.receipt_id,
                    "review_key": args.review_key,
                    "decision": args.decision,
                    "reviewer": args.reviewer,
                    "note": args.note,
                    "target_version": args.target_version,
                }
            )
        else:
            parser.error(f"Unsupported command {args.command}")
            return 2

        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except OptimisticLockError as exc:
        print(
            json.dumps(
                {
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        "expected_version": exc.expected_version,
                        "actual_version": exc.actual_version,
                    }
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        code = getattr(exc, "code", type(exc).__name__)
        print(
            json.dumps({"error": {"code": code, "message": str(exc)}}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
