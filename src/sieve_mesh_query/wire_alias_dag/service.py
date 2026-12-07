"""Public facade for synonym DAG building, beam rewriting, and substitution blocking."""

from __future__ import annotations

import threading
from typing import Any

from sieve_mesh_query.aperture_conv.service import ApertureConversionService
from sieve_mesh_query.mesh_vocab_vault.service import MeshVocabVaultService
from sieve_mesh_query.wire_alias_dag.contracts import (
    RewriteBranch,
    RewriteTreeResult,
    SubstitutionBlockSlip,
)
from sieve_mesh_query.wire_alias_dag.scc_beam_rewriter import (
    CertifiedAliasDag,
    bounded_beam_rewrite,
    build_certified_dag,
)


class WireAliasDagService:
    """Builds cycle-free alloy/weave rewrite trees and blocks unsafe substitutions."""

    def __init__(
        self,
        vault: MeshVocabVaultService | None = None,
        aperture_service: ApertureConversionService | None = None,
        open_area_tolerance_pct: float = 3.5,
        beam_width: int = 4,
        max_depth: int = 4,
    ) -> None:
        self._vault = vault
        self._aperture = aperture_service or ApertureConversionService()
        self._open_area_tolerance_pct = open_area_tolerance_pct
        self._beam_width = beam_width
        self._max_depth = max_depth
        self._lock = threading.RLock()
        self._cached_hash: str | None = None
        self._cached_dag: CertifiedAliasDag | None = None
        self._invalidation_count: int = 0

    def on_config_invalidated(self, config_hash: str, version: int) -> None:
        """Invalidate cached synonym DAG when vocabulary edition changes."""
        with self._lock:
            if self._cached_hash != config_hash:
                self._cached_hash = None
                self._cached_dag = None
                self._invalidation_count += 1

    def cache_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cached_hash": self._cached_hash,
                "has_dag": self._cached_dag is not None,
                "invalidation_count": self._invalidation_count,
            }

    def _get_or_build_dag(
        self,
        override_edges: list[dict[str, Any]] | None,
        override_alloys: dict[str, dict[str, Any]] | None,
        override_hash: str,
    ) -> tuple[CertifiedAliasDag, str, bool]:
        if override_edges is not None or self._vault is None:
            dag = build_certified_dag(
                raw_edges=override_edges or [],
                alloy_grades=override_alloys or {},
                open_area_tolerance_pct=self._open_area_tolerance_pct,
            )
            return dag, override_hash, False

        edition = self._vault.current_edition()
        with self._lock:
            if self._cached_hash == edition.config_hash and self._cached_dag is not None:
                return self._cached_dag, edition.config_hash, True
            dag = build_certified_dag(
                raw_edges=edition.payload.get("synonym_edges", []),
                alloy_grades=edition.payload.get("alloy_grades", {}),
                open_area_tolerance_pct=self._open_area_tolerance_pct,
            )
            self._cached_hash = edition.config_hash
            self._cached_dag = dag
            return dag, edition.config_hash, False

    def rewrite_terms(
        self,
        source_terms: list[str],
        requested_substitute: str | None = None,
        mesh_count: float | None = 200.0,
        override_edges: list[dict[str, Any]] | None = None,
        override_alloys: dict[str, dict[str, Any]] | None = None,
        override_hash: str = "standalone",
    ) -> RewriteTreeResult:
        dag, cfg_hash, cache_hit = self._get_or_build_dag(
            override_edges=override_edges,
            override_alloys=override_alloys,
            override_hash=override_hash,
        )
        branches: list[RewriteBranch] = []
        for term in source_terms:
            branches.extend(
                bounded_beam_rewrite(
                    dag=dag,
                    start_term=term,
                    beam_width=self._beam_width,
                    max_depth=self._max_depth,
                )
            )

        slips = list(dag.blocked_slips)
        if requested_substitute:
            slips.extend(
                self._check_explicit_substitute(
                    source_terms=source_terms,
                    requested_substitute=requested_substitute,
                    mesh_count=mesh_count,
                    alloy_ranks=dag.alloy_ranks,
                )
            )

        diagnostics: list[str] = []
        if dag.detected_cycles:
            diagnostics.append(f"BROKEN_SCC_CYCLES:{len(dag.detected_cycles)}")
        if slips:
            diagnostics.append(f"BLOCKED_SUBSTITUTIONS:{len(slips)}")

        return RewriteTreeResult(
            source_terms=tuple(source_terms),
            canonical_branches=tuple(branches),
            blocked_slips=tuple(slips),
            detected_cycles=dag.detected_cycles,
            pruned_cycle_edges=dag.pruned_cycle_edges,
            config_hash=cfg_hash,
            cache_hit=cache_hit,
            is_dag_certified=True,
            diagnostics=tuple(diagnostics),
        )

    def _check_explicit_substitute(
        self,
        source_terms: list[str],
        requested_substitute: str,
        mesh_count: float | None,
        alloy_ranks: dict[str, int],
    ) -> list[SubstitutionBlockSlip]:
        extra: list[SubstitutionBlockSlip] = []
        req_upper = requested_substitute.strip().upper()
        for src in source_terms:
            src_upper = src.strip().upper()
            if src_upper in alloy_ranks and req_upper in alloy_ranks:
                if alloy_ranks[req_upper] < alloy_ranks[src_upper]:
                    extra.append(
                        SubstitutionBlockSlip(
                            block_code="ALLOY_CORROSION_DOWNGRADE",
                            src=src,
                            dst=requested_substitute,
                            edge_type="alloy",
                            src_open_pct=0.0,
                            dst_open_pct=0.0,
                            open_area_delta_pct=0.0,
                            reason=f"Requested substitute {requested_substitute} downgrades alloy corrosion resistance from {src}",
                            scope="REQUESTED_SUBSTITUTE",
                        )
                    )
            if mesh_count is not None and (
                "weave" in src.lower() or "编织" in src or "weave" in requested_substitute.lower() or "twill" in requested_substitute.lower()
            ):
                src_spec = self._aperture.convert(mesh_count=mesh_count, weave_pattern=src)
                dst_spec = self._aperture.convert(mesh_count=mesh_count, weave_pattern=requested_substitute)
                delta = abs(float(dst_spec.open_area_pct) - float(src_spec.open_area_pct))
                if delta > self._open_area_tolerance_pct:
                    extra.append(
                        SubstitutionBlockSlip(
                            block_code="OPEN_AREA_MISMATCH",
                            src=src,
                            dst=requested_substitute,
                            edge_type="weave",
                            src_open_pct=float(src_spec.open_area_pct),
                            dst_open_pct=float(dst_spec.open_area_pct),
                            open_area_delta_pct=delta,
                            reason=(
                                f"Requested weave substitute {requested_substitute} shifts open-area ratio by "
                                f"{delta:.2f}% (> {self._open_area_tolerance_pct:.2f}%)"
                            ),
                            scope="REQUESTED_SUBSTITUTE",
                        )
                    )
        return extra
