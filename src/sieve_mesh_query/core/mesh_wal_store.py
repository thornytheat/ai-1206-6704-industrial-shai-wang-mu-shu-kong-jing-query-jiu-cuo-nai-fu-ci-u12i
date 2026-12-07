"""SQLite WAL persistence primitives, optimistic concurrency, atomic export, and config invalidation."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator


class OptimisticLockError(RuntimeError):
    """Raised when a dictionary mutation supplies a stale expected_version."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.code = "STALE_VERSION_CONFLICT"
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Optimistic lock mismatch: expected version {expected_version}, "
            f"active version is {actual_version}"
        )


class StorageWriteError(RuntimeError):
    """Raised or returned as fallback metadata when disk persistence fails."""

    def __init__(self, code: str, target_path: str, detail: str) -> None:
        self.code = code
        self.target_path = target_path
        self.detail = detail
        super().__init__(f"{code}: {target_path} ({detail})")


@dataclass(frozen=True)
class PersistencePaths:
    """Resolved filesystem paths for SQLite WAL store, configs, and JSON exports."""

    db_path: Path
    standards_path: Path
    policies_path: Path
    export_dir: Path


def default_paths_from_env() -> PersistencePaths:
    """Resolve runtime paths from SMQ_* environment variables with project-relative fallbacks."""
    pkg_root = Path(__file__).resolve().parents[3]
    db_raw = os.environ.get("SMQ_DB_PATH") or str(pkg_root / "data" / "sieve_mesh_vocab.sqlite3")
    std_raw = os.environ.get("SMQ_STANDARDS_PATH") or str(pkg_root / "configs" / "sieve_standards.json")
    pol_raw = os.environ.get("SMQ_POLICIES_PATH") or str(pkg_root / "configs" / "corrosion_policies.json")
    exp_raw = os.environ.get("SMQ_EXPORT_DIR") or str(pkg_root / "data" / "exports")
    return PersistencePaths(
        db_path=Path(db_raw),
        standards_path=Path(std_raw),
        policies_path=Path(pol_raw),
        export_dir=Path(exp_raw),
    )


def canonical_config_hash(payload: Any) -> str:
    """Compute deterministic SHA-256 hex digest over canonical JSON serialization."""
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def atomic_write_json(target_path: Path, payload: Any) -> dict[str, Any]:
    """Write JSON atomically via NamedTemporaryFile + os.replace with read-only fallback."""
    resolved = Path(target_path)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "persisted": False,
            "fallback_mode": "MEMORY_ONLY",
            "error_code": "READONLY_EXPORT_PARENT",
            "target_path": str(resolved),
            "detail": str(exc),
        }

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(resolved.parent),
            prefix=f".{resolved.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp_path), str(resolved))
        return {
            "persisted": True,
            "fallback_mode": "DISK_ATOMIC",
            "error_code": None,
            "target_path": str(resolved),
            "bytes_written": len(encoded.encode("utf-8")),
        }
    except OSError as exc:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return {
            "persisted": False,
            "fallback_mode": "MEMORY_ONLY",
            "error_code": "READONLY_EXPORT_WRITE_FAILED",
            "target_path": str(resolved),
            "detail": str(exc),
        }


class ConfigInvalidationHub:
    """Thread-safe observer registry broadcasting config_hash changes to downstream caches."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._listeners: dict[str, Callable[[str, int], None]] = {}
        self._active_hash: str = ""
        self._active_version: int = 0
        self._history: list[tuple[int, str]] = []

    def register(self, subscriber_name: str, callback: Callable[[str, int], None]) -> None:
        with self._lock:
            self._listeners[subscriber_name] = callback

    def unregister(self, subscriber_name: str) -> None:
        with self._lock:
            self._listeners.pop(subscriber_name, None)

    def notify(self, config_hash: str, version: int) -> list[str]:
        with self._lock:
            self._active_hash = config_hash
            self._active_version = version
            self._history.append((version, config_hash))
            items = list(self._listeners.items())
        notified: list[str] = []
        for name, callback in items:
            callback(config_hash, version)
            notified.append(name)
        return notified

    @property
    def active_hash(self) -> str:
        with self._lock:
            return self._active_hash

    @property
    def active_version(self) -> int:
        with self._lock:
            return self._active_version

    def snapshot_history(self) -> list[tuple[int, str]]:
        with self._lock:
            return list(self._history)


class MeshWalStore:
    """SQLite WAL connection manager with BEGIN IMMEDIATE locking and memory fallback."""

    def __init__(self, db_path: Path | str, hub: ConfigInvalidationHub | None = None) -> None:
        self.db_path = Path(db_path)
        self.hub = hub or ConfigInvalidationHub()
        self._lock = threading.RLock()
        self._memory_fallback = False
        self._fallback_reason: str | None = None
        self._mem_conn: sqlite3.Connection | None = None
        self._ensure_schema()

    def _connect_raw(self) -> sqlite3.Connection:
        if self._memory_fallback:
            if self._mem_conn is None:
                self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
                self._mem_conn.row_factory = sqlite3.Row
            return self._mem_conn

        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            return conn
        except (OSError, sqlite3.Error) as exc:
            self._memory_fallback = True
            self._fallback_reason = f"{type(exc).__name__}: {exc}"
            self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            self._mem_conn.row_factory = sqlite3.Row
            return self._mem_conn

    def _ensure_schema(self) -> None:
        with self._lock:
            conn = self._connect_raw()
            close_after = not self._memory_fallback
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS vocab_editions (
                        version INTEGER PRIMARY KEY,
                        edition_tag TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        author TEXT NOT NULL,
                        change_summary TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        is_active INTEGER NOT NULL DEFAULT 0,
                        parent_version INTEGER,
                        created_at_utc TEXT NOT NULL
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS vocab_pointer (
                        singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                        active_version INTEGER NOT NULL,
                        active_config_hash TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sieve_receipts (
                        receipt_id TEXT PRIMARY KEY,
                        query_id TEXT NOT NULL,
                        raw_query TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        vocab_version INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        block_codes_json TEXT NOT NULL,
                        rewrite_tree_json TEXT NOT NULL,
                        calibration_json TEXT NOT NULL,
                        policy_json TEXT,
                        context_json TEXT,
                        idempotency_key TEXT,
                        created_at_utc TEXT NOT NULL
                    );
                    """
                )
                # Online additive migration for databases created by earlier snapshots.
                receipt_columns = {
                    str(row["name"]): row for row in conn.execute("PRAGMA table_info(sieve_receipts)").fetchall()
                }
                for column, declaration in (
                    ("policy_json", "TEXT"),
                    ("context_json", "TEXT"),
                    ("idempotency_key", "TEXT"),
                ):
                    if column not in receipt_columns:
                        conn.execute(f"ALTER TABLE sieve_receipts ADD COLUMN {column} {declaration}")
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_sieve_receipts_idempotency_key "
                    "ON sieve_receipts(idempotency_key)"
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                if close_after:
                    conn.close()

    @contextmanager
    def immediate_tx(self) -> Iterator[sqlite3.Connection]:
        """Acquire a serialized BEGIN IMMEDIATE transaction on the WAL database."""
        with self._lock:
            conn = self._connect_raw()
            close_after = not self._memory_fallback
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
            finally:
                if close_after:
                    conn.close()

    def storage_status(self) -> dict[str, Any]:
        journal_mode = "memory" if self._memory_fallback else "wal"
        if not self._memory_fallback:
            with self._lock:
                conn = self._connect_raw()
                try:
                    row = conn.execute("PRAGMA journal_mode;").fetchone()
                    if row is not None:
                        journal_mode = str(row[0]).lower()
                finally:
                    conn.close()
        return {
            "db_path": str(self.db_path),
            "journal_mode": journal_mode,
            "memory_fallback": self._memory_fallback,
            "fallback_reason": self._fallback_reason,
            "active_hash": self.hub.active_hash,
            "active_version": self.hub.active_version,
        }
