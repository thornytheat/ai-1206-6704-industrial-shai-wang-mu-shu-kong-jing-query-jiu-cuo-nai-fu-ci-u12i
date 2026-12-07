"""Public facade for synonym DAG building, beam rewriting, and substitution blocking."""

from __future__ import annotations

import math
import threading
from typing import Any

from sieve_mesh_query.aperture_conv.service import ApertureConversionService
from sieve_mesh_query.mesh_vocab_vault.contracts import VocabEdition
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


def resolve_canonical_alloy_in_dag(
    raw_alloy: str,
    dag: CertifiedAliasDag,
    alloy_grades: dict[str, dict[str, Any]],
    max_depth: int = 4,
) -> str:
    """Resolve an alloy alias to a registered grade key via shortest deterministic graph path.

    Prefers the fewest alias hops (direct alias -> canonical grade), then highest edge
    weight product.  Uses the certified (safety-filtered, cycle-broken) adjacency so the
    resolution shares exactly the same edition graph as beam alias recall.
    """
    grade_keys = {str(k).upper(): str(k) for k in alloy_grades.keys()}
    start = str(raw_alloy).strip()
    if not start:
        return raw_alloy
    if start.upper() in grade_keys:
        return grade_keys[start.upper()]

    best_key: tuple[int, float, tuple[str, ...]] | None = None
    best_terminal: str | None = None
    # Frontier entries: (node, path, log_weight_sum, seen_nodes).
    frontier: list[tuple[str, tuple[str, ...], float, frozenset[str]]] = [
        (start, (start,), 0.0, frozenset({start}))
    ]
    for _depth in range(max_depth):
        next_frontier: list[tuple[str, tuple[str, ...], float, frozenset[str]]] = []
        for node, path, log_score, seen in frontier:
            for edge in dag.adjacency.get(node, ()):
                if edge.edge_type != "alloy":
                    continue
                dst = edge.dst
                if dst in seen:
                    continue
                new_path = path + (dst,)
                new_score = log_score + math.log(max(edge.weight, 1e-6))
                if dst.upper() in grade_keys:
                    key = (len(new_path) - 1, -new_score, new_path)
                    if best_key is None or key < best_key:
                        best_key = key
                        best_terminal = dst
                else:
                    next_frontier.append((dst, new_path, new_score, seen | {dst}))
        frontier = next_frontier
        if not frontier:
            break
    if best_terminal is not None:
        return grade_keys[best_terminal.upper()]
    return raw_alloy


def resolve_canonical_alloy_token(
    raw_alloy: str,
    alloy_grades: dict[str, dict[str, Any]],
    synonym_edges: list[dict[str, Any]],
    open_area_tolerance_pct: float = 3.5,
) -> str:
    """Build the edition's certified DAG and resolve an alloy alias to its canonical grade."""
    dag = build_certified_dag(
        raw_edges=synonym_edges,
        alloy_grades=alloy_grades,
        open_area_tolerance_pct=open_area_tolerance_pct,
    )
    return resolve_canonical_alloy_in_dag(raw_alloy, dag, alloy_grades)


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

    def resolve_canonical_alloy(
        self,
        raw_alloy: str,
        pinned_edition: VocabEdition | None = None,
    ) -> str:
        """Resolve an alloy alias via the same pinned edition graph used by rewrite recall."""
        if self._vault is None and pinned_edition is None:
            return raw_alloy
        edition = pinned_edition or self._vault.current_edition()  # type: ignore[union-attr]
        dag, _cfg_hash, _cache_hit = self._get_or_build_dag(
            override_edges=None,
            override_alloys=None,
            override_hash=edition.config_hash,
            pinned_edition=edition,
        )
        return resolve_canonical_alloy_in_dag(
            raw_alloy=raw_alloy,
            dag=dag,
            alloy_grades=edition.payload.get("alloy_grades", {}),
        )

    def _get_or_build_dag(
        self,
        override_edges: list[dict[str, Any]] | None,
        override_alloys: dict[str, dict[str, Any]] | None,
        override_hash: str,
        pinned_edition: VocabEdition | None = None,
    ) -> tuple[CertifiedAliasDag, str, bool]:
        if override_edges is not None or self._vault is None:
            dag = build_certified_dag(
                raw_edges=override_edges or [],
                alloy_grades=override_alloys or {},
                open_area_tolerance_pct=self._open_area_tolerance_pct,
            )
            return dag, override_hash, False

        # A pinned snapshot makes alias recall atomic with the caller's edition even
        # if a concurrent publish swaps the active pointer mid-evaluation.
        edition = pinned_edition or self._vault.current_edition()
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
        pinned_edition: VocabEdition | None = None,
    ) -> RewriteTreeResult:
        dag, cfg_hash, cache_hit = self._get_or_build_dag(
            override_edges=override_edges,
            override_alloys=override_alloys,
            override_hash=override_hash,
            pinned_edition=pinned_edition,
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
