"""Data contracts for wire-alloy & weave synonym DAG rewriting and substitution blocking."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class AliasGraphError(ValueError):
    """Raised on malformed synonym edge definitions or invalid beam parameters."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class SynonymEdge:
    """Directed synonym / substitution edge in the wire-alloy and weave graph."""

    src: str
    dst: str
    weight: float
    edge_type: str
    src_open_pct: float
    dst_open_pct: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "src": self.src,
            "dst": self.dst,
            "weight": round(self.weight, 4),
            "edge_type": self.edge_type,
            "src_open_pct": round(self.src_open_pct, 4),
            "dst_open_pct": round(self.dst_open_pct, 4),
        }


@dataclass(frozen=True)
class SubstitutionBlockSlip:
    """Audit slip emitted whenever a candidate substitution or cyclic edge is blocked."""

    block_code: str
    src: str
    dst: str
    edge_type: str
    src_open_pct: float
    dst_open_pct: float
    open_area_delta_pct: float
    reason: str
    scope: str = "GRAPH_EDGE"

    def as_dict(self) -> dict[str, Any]:
        return {
            "block_code": self.block_code,
            "src": self.src,
            "dst": self.dst,
            "edge_type": self.edge_type,
            "src_open_pct": round(self.src_open_pct, 4),
            "dst_open_pct": round(self.dst_open_pct, 4),
            "open_area_delta_pct": round(self.open_area_delta_pct, 4),
            "reason": self.reason,
            "scope": self.scope,
        }


@dataclass(frozen=True)
class RewriteBranch:
    """Single beam-searched canonical rewrite path."""

    path: tuple[str, ...]
    edge_types: tuple[str, ...]
    raw_score: float
    normalized_score: float
    terminal_term: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": list(self.path),
            "edge_types": list(self.edge_types),
            "raw_score": round(self.raw_score, 6),
            "normalized_score": round(self.normalized_score, 6),
            "terminal_term": self.terminal_term,
        }


@dataclass(frozen=True)
class RewriteTreeResult:
    """Complete rewrite tree, SCC cycle diagnostics, and blocked substitution slips."""

    source_terms: tuple[str, ...]
    canonical_branches: tuple[RewriteBranch, ...]
    blocked_slips: tuple[SubstitutionBlockSlip, ...]
    detected_cycles: tuple[str, ...]
    pruned_cycle_edges: tuple[str, ...]
    config_hash: str
    cache_hit: bool
    is_dag_certified: bool = True
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_terms": list(self.source_terms),
            "canonical_branches": [b.as_dict() for b in self.canonical_branches],
            "blocked_slips": [s.as_dict() for s in self.blocked_slips],
            "detected_cycles": list(self.detected_cycles),
            "pruned_cycle_edges": list(self.pruned_cycle_edges),
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "is_dag_certified": self.is_dag_certified,
            "diagnostics": list(self.diagnostics),
        }
