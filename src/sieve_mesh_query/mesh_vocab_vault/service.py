"""Public facade for optimistic-locked sieve dictionary publishing and rollback."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sieve_mesh_query.core.mesh_wal_store import MeshWalStore
from sieve_mesh_query.mesh_vocab_vault.contracts import VocabEdition, VocabMutationResult
from sieve_mesh_query.mesh_vocab_vault.edition_ledger import VocabEditionLedger


class MeshVocabVaultService:
    """Manages active sieve metallurgy/corrosion editions and broadcasts config_hash invalidations."""

    def __init__(self, store: MeshWalStore, policies_path: Path | None = None) -> None:
        self._store = store
        self._ledger = VocabEditionLedger(store=store, seed_path=policies_path)

    def current_edition(self) -> VocabEdition:
        return self._ledger.active_edition()

    def current_config_hash(self) -> str:
        return self._ledger.active_edition().config_hash

    def list_editions(self) -> list[VocabEdition]:
        return self._ledger.list_editions()

    def get_edition(self, version: int) -> VocabEdition:
        """Fetch an immutable historical edition snapshot for same-version replay."""
        return self._ledger.get_edition(version)

    def publish(
        self,
        edition_tag: str,
        payload: dict[str, Any],
        expected_version: int,
        author: str = "sieve-admin",
        change_summary: str = "Dictionary publish",
    ) -> VocabMutationResult:
        edition, prev_ver, prev_hash = self._ledger.publish_edition(
            edition_tag=edition_tag,
            payload=payload,
            expected_version=expected_version,
            author=author,
            change_summary=change_summary,
        )
        notified = self._store.hub.notify(edition.config_hash, edition.version)
        return VocabMutationResult(
            action="PUBLISH",
            edition=edition,
            previous_version=prev_ver,
            previous_config_hash=prev_hash,
            invalidated_modules=tuple(notified),
        )

    def rollback(
        self,
        target_version: int,
        expected_version: int,
    ) -> VocabMutationResult:
        edition, prev_ver, prev_hash = self._ledger.rollback_edition(
            target_version=target_version,
            expected_version=expected_version,
        )
        notified = self._store.hub.notify(edition.config_hash, edition.version)
        return VocabMutationResult(
            action="ROLLBACK",
            edition=edition,
            previous_version=prev_ver,
            previous_config_hash=prev_hash,
            invalidated_modules=tuple(notified),
        )
