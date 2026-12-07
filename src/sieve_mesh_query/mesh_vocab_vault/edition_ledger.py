"""SQLite WAL edition ledger implementing BEGIN IMMEDIATE optimistic locking."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sieve_mesh_query.core.mesh_wal_store import (
    MeshWalStore,
    OptimisticLockError,
    canonical_config_hash,
)
from sieve_mesh_query.mesh_vocab_vault.contracts import VocabEdition, VocabVaultError


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_seed_payload() -> dict[str, Any]:
    """Fallback seed payload when no external corrosion_policies.json is supplied."""
    return {
        "edition_tag": "vocab-2026.12.01-r1",
        "alloy_grades": {
            "Q235": {"rank": 10, "max_temp_c": 120.0, "chloride_ppm_limit": 20.0, "acid_resistant": False, "canonical": "Q235-CARBON"},
            "SUS304": {"rank": 20, "max_temp_c": 420.0, "chloride_ppm_limit": 150.0, "acid_resistant": False, "canonical": "SUS304"},
            "SUS316": {"rank": 30, "max_temp_c": 520.0, "chloride_ppm_limit": 450.0, "acid_resistant": True, "canonical": "SUS316"},
            "SUS316L": {"rank": 40, "max_temp_c": 580.0, "chloride_ppm_limit": 1000.0, "acid_resistant": True, "canonical": "SUS316L"},
            "DUPLEX2205": {"rank": 50, "max_temp_c": 300.0, "chloride_ppm_limit": 3500.0, "acid_resistant": True, "canonical": "2205-DUPLEX"},
            "HASTELLOY_C276": {"rank": 60, "max_temp_c": 650.0, "chloride_ppm_limit": 20000.0, "acid_resistant": True, "canonical": "HC-276"},
            "TITANIUM_GR2": {"rank": 65, "max_temp_c": 380.0, "chloride_ppm_limit": 30000.0, "acid_resistant": True, "canonical": "TA2-TI"},
        },
        "synonym_edges": [
            {"src": "316L", "dst": "SUS316L", "weight": 0.98, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "SUS316L", "dst": "022Cr17Ni12Mo2", "weight": 0.94, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "022Cr17Ni12Mo2", "dst": "SUS316L", "weight": 0.81, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "SUS316L", "dst": "SUS304", "weight": 0.52, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "SUS316L", "dst": "DUPLEX2205", "weight": 0.89, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 33.8},
            {"src": "斜纹编织", "dst": "twill_weave", "weight": 0.95, "edge_type": "weave", "src_open_pct": 33.0, "dst_open_pct": 33.0},
            {"src": "平纹编织", "dst": "plain_weave", "weight": 0.96, "edge_type": "weave", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "twill_weave", "dst": "dutch_twill", "weight": 0.61, "edge_type": "weave", "src_open_pct": 33.0, "dst_open_pct": 12.3},
        ],
        "corrosion_rules": [
            {
                "rule_id": "POL-ACID-01",
                "category": "acid_ban",
                "priority": 400,
                "medium": "hydrochloric_acid",
                "blocked_alloys": ["Q235", "SUS304", "SUS316"],
                "max_ph": 2.5,
                "window_start_utc": "2026-01-01T00:00:00Z",
                "window_end_utc": "2027-01-01T00:00:00Z",
                "action": "BLOCK",
                "reason": "Strong acid pickling medium prohibits carbon steel and low-alloy grades",
            },
            {
                "rule_id": "POL-CL-02",
                "category": "chloride_limit",
                "priority": 300,
                "medium": "chloride_brine",
                "blocked_alloys": ["Q235", "SUS304"],
                "chloride_ppm_max": 200.0,
                "window_start_utc": "2026-06-01T00:00:00+08:00",
                "window_end_utc": "2026-12-31T23:59:59Z",
                "action": "BLOCK",
                "reason": "Chloride pitting limit exceeded for SUS304/Q235",
            },
        ],
    }


def load_seed_payload(policies_path: Path | None) -> dict[str, Any]:
    """Load initial dictionary payload from JSON or fall back to built-in seed."""
    if policies_path is not None and policies_path.is_file():
        loaded = json.loads(policies_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    return default_seed_payload()


def normalize_vocab_payload(payload: dict[str, Any], base_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and merge incoming edition payload with structural defaults."""
    if not isinstance(payload, dict):
        raise VocabVaultError("INVALID_PAYLOAD", "Dictionary payload must be a JSON object")
    base = base_payload or {}
    alloy_grades = payload.get("alloy_grades", base.get("alloy_grades", {}))
    synonym_edges = payload.get("synonym_edges", base.get("synonym_edges", []))
    corrosion_rules = payload.get("corrosion_rules", base.get("corrosion_rules", []))
    if not isinstance(alloy_grades, dict) or not alloy_grades:
        raise VocabVaultError("EMPTY_ALLOY_GRADES", "alloy_grades must be a non-empty mapping")
    if not isinstance(synonym_edges, list):
        raise VocabVaultError("INVALID_SYNONYM_EDGES", "synonym_edges must be a list")
    if not isinstance(corrosion_rules, list):
        raise VocabVaultError("INVALID_CORROSION_RULES", "corrosion_rules must be a list")
    return {
        "alloy_grades": alloy_grades,
        "synonym_edges": synonym_edges,
        "corrosion_rules": corrosion_rules,
    }


def row_to_edition(row: Any) -> VocabEdition:
    return VocabEdition(
        version=int(row["version"]),
        edition_tag=str(row["edition_tag"]),
        config_hash=str(row["config_hash"]),
        author=str(row["author"]),
        change_summary=str(row["change_summary"]),
        payload=json.loads(str(row["payload_json"])),
        is_active=bool(int(row["is_active"])),
        parent_version=None if row["parent_version"] is None else int(row["parent_version"]),
        created_at_utc=str(row["created_at_utc"]),
    )


class VocabEditionLedger:
    """Persistent WAL ledger managing edition history and atomic pointer swaps."""

    def __init__(self, store: MeshWalStore, seed_path: Path | None = None) -> None:
        self.store = store
        self._seed_if_empty(seed_path)

    def _seed_if_empty(self, seed_path: Path | None) -> None:
        raw_seed = load_seed_payload(seed_path)
        tag = str(raw_seed.get("edition_tag") or "vocab-2026.12.01-r1")
        normalized = normalize_vocab_payload(raw_seed)
        cfg_hash = canonical_config_hash(normalized)
        now = _utc_now_iso()

        with self.store.immediate_tx() as conn:
            ptr = conn.execute("SELECT active_version, active_config_hash FROM vocab_pointer WHERE singleton_id = 1").fetchone()
            if ptr is not None:
                active_ver = int(ptr["active_version"])
                active_hash = str(ptr["active_config_hash"])
            else:
                conn.execute(
                    """
                    INSERT INTO vocab_editions (
                        version, edition_tag, config_hash, author, change_summary,
                        payload_json, is_active, parent_version, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, NULL, ?)
                    """,
                    (
                        1,
                        tag,
                        cfg_hash,
                        "system-bootstrap",
                        "Initial industrial sieve corrosion & synonym vocabulary",
                        json.dumps(normalized, ensure_ascii=False, sort_keys=True),
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO vocab_pointer (singleton_id, active_version, active_config_hash, updated_at_utc)
                    VALUES (1, 1, ?, ?)
                    """,
                    (cfg_hash, now),
                )
                active_ver = 1
                active_hash = cfg_hash
        self.store.hub.notify(active_hash, active_ver)

    def active_edition(self) -> VocabEdition:
        with self.store.immediate_tx() as conn:
            row = conn.execute(
                """
                SELECT e.* FROM vocab_editions e
                JOIN vocab_pointer p ON e.version = p.active_version
                WHERE p.singleton_id = 1
                """
            ).fetchone()
            if row is None:
                raise VocabVaultError("MISSING_ACTIVE_POINTER", "vocab_pointer is missing active edition")
            return row_to_edition(row)

    def list_editions(self) -> list[VocabEdition]:
        with self.store.immediate_tx() as conn:
            rows = conn.execute("SELECT * FROM vocab_editions ORDER BY version ASC").fetchall()
            return [row_to_edition(r) for r in rows]

    def get_edition(self, version: int) -> VocabEdition:
        """Return the immutable stored snapshot of a specific edition (used by replay/adjudication)."""
        with self.store.immediate_tx() as conn:
            row = conn.execute("SELECT * FROM vocab_editions WHERE version = ?", (int(version),)).fetchone()
            if row is None:
                raise VocabVaultError("UNKNOWN_EDITION_VERSION", f"edition version {version} does not exist")
            return row_to_edition(row)

    def publish_edition(
        self,
        edition_tag: str,
        payload: dict[str, Any],
        expected_version: int,
        author: str = "sieve-admin",
        change_summary: str = "Dictionary publish",
    ) -> tuple[VocabEdition, int, str]:
        if not edition_tag or not edition_tag.strip():
            raise VocabVaultError("EMPTY_EDITION_TAG", "edition_tag cannot be blank")
        now = _utc_now_iso()
        with self.store.immediate_tx() as conn:
            ptr = conn.execute("SELECT active_version, active_config_hash FROM vocab_pointer WHERE singleton_id = 1").fetchone()
            if ptr is None:
                raise VocabVaultError("MISSING_ACTIVE_POINTER", "vocab_pointer missing")
            actual_ver = int(ptr["active_version"])
            prev_hash = str(ptr["active_config_hash"])
            if expected_version != actual_ver:
                raise OptimisticLockError(expected_version=expected_version, actual_version=actual_ver)

            cur_row = conn.execute("SELECT payload_json FROM vocab_editions WHERE version = ?", (actual_ver,)).fetchone()
            base_payload = json.loads(str(cur_row["payload_json"])) if cur_row else {}
            normalized = normalize_vocab_payload(payload, base_payload=base_payload)
            new_hash = canonical_config_hash(normalized)

            max_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS max_ver FROM vocab_editions").fetchone()
            next_ver = int(max_row["max_ver"]) + 1

            conn.execute("UPDATE vocab_editions SET is_active = 0 WHERE is_active = 1")
            conn.execute(
                """
                INSERT INTO vocab_editions (
                    version, edition_tag, config_hash, author, change_summary,
                    payload_json, is_active, parent_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    next_ver,
                    edition_tag.strip(),
                    new_hash,
                    author.strip() or "sieve-admin",
                    change_summary.strip() or "Dictionary publish",
                    json.dumps(normalized, ensure_ascii=False, sort_keys=True),
                    actual_ver,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE vocab_pointer
                SET active_version = ?, active_config_hash = ?, updated_at_utc = ?
                WHERE singleton_id = 1
                """,
                (next_ver, new_hash, now),
            )
            inserted = conn.execute("SELECT * FROM vocab_editions WHERE version = ?", (next_ver,)).fetchone()
            return row_to_edition(inserted), actual_ver, prev_hash

    def rollback_edition(
        self,
        target_version: int,
        expected_version: int,
    ) -> tuple[VocabEdition, int, str]:
        now = _utc_now_iso()
        with self.store.immediate_tx() as conn:
            ptr = conn.execute("SELECT active_version, active_config_hash FROM vocab_pointer WHERE singleton_id = 1").fetchone()
            if ptr is None:
                raise VocabVaultError("MISSING_ACTIVE_POINTER", "vocab_pointer missing")
            actual_ver = int(ptr["active_version"])
            prev_hash = str(ptr["active_config_hash"])
            if expected_version != actual_ver:
                raise OptimisticLockError(expected_version=expected_version, actual_version=actual_ver)
            if target_version == actual_ver:
                raise VocabVaultError("NOOP_ROLLBACK_TARGET", f"target_version {target_version} is already active")

            target_row = conn.execute("SELECT * FROM vocab_editions WHERE version = ?", (target_version,)).fetchone()
            if target_row is None:
                raise VocabVaultError("UNKNOWN_TARGET_VERSION", f"target_version {target_version} does not exist")

            target_hash = str(target_row["config_hash"])
            conn.execute("UPDATE vocab_editions SET is_active = 0 WHERE is_active = 1")
            conn.execute("UPDATE vocab_editions SET is_active = 1 WHERE version = ?", (target_version,))
            conn.execute(
                """
                UPDATE vocab_pointer
                SET active_version = ?, active_config_hash = ?, updated_at_utc = ?
                WHERE singleton_id = 1
                """,
                (target_version, target_hash, now),
            )
            updated = conn.execute("SELECT * FROM vocab_editions WHERE version = ?", (target_version,)).fetchone()
            return row_to_edition(updated), actual_ver, prev_hash
