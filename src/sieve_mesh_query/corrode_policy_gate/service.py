"""Public facade for corrosion policy evaluation and config_hash cache invalidation."""

from __future__ import annotations

import threading
from typing import Any

from sieve_mesh_query.corrode_policy_gate.contracts import (
    AlloyExposureRequest,
    PolicyDecision,
    PolicyRule,
)
from sieve_mesh_query.corrode_policy_gate.policy_arbiter import (
    arbitrate_policy,
    compile_policy_rules,
)
from sieve_mesh_query.mesh_vocab_vault.contracts import VocabEdition
from sieve_mesh_query.mesh_vocab_vault.service import MeshVocabVaultService


class CorrodePolicyGateService:
    """Priority-arbitrated corrosion policy evaluator with versioned rule cache."""

    def __init__(self, vault: MeshVocabVaultService | None = None) -> None:
        self._vault = vault
        self._lock = threading.RLock()
        self._cached_hash: str | None = None
        self._cached_rules: tuple[PolicyRule, ...] = ()
        self._invalidation_count: int = 0

    def on_config_invalidated(self, config_hash: str, version: int) -> None:
        """Invalidate compiled policy cache when vocabulary edition changes."""
        with self._lock:
            if self._cached_hash != config_hash:
                self._cached_hash = None
                self._cached_rules = ()
                self._invalidation_count += 1

    def cache_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cached_hash": self._cached_hash,
                "rule_count": len(self._cached_rules),
                "invalidation_count": self._invalidation_count,
            }

    def evaluate(
        self,
        req: AlloyExposureRequest,
        override_rules: list[dict[str, Any]] | None = None,
        override_hash: str = "standalone",
        pinned_edition: VocabEdition | None = None,
    ) -> PolicyDecision:
        if override_rules is not None:
            compiled = compile_policy_rules(override_rules)
            return arbitrate_policy(compiled, req, config_hash=override_hash, cache_hit=False)

        if self._vault is None:
            return arbitrate_policy((), req, config_hash="empty", cache_hit=False)

        # Use the caller-pinned edition so corrosion arbitration shares the exact
        # same dictionary snapshot as alias recall within one receipt evaluation.
        edition = pinned_edition or self._vault.current_edition()
        with self._lock:
            if self._cached_hash == edition.config_hash and self._cached_rules:
                compiled = self._cached_rules
                cache_hit = True
            else:
                compiled = compile_policy_rules(edition.payload.get("corrosion_rules", []))
                self._cached_hash = edition.config_hash
                self._cached_rules = compiled
                cache_hit = False

        return arbitrate_policy(compiled, req, config_hash=edition.config_hash, cache_hit=cache_hit)
