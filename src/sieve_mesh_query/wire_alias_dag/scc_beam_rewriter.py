"""Iterative Tarjan SCC cycle detection, cycle breaking, and bounded beam search."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from sieve_mesh_query.wire_alias_dag.contracts import (
    AliasGraphError,
    RewriteBranch,
    SubstitutionBlockSlip,
    SynonymEdge,
)


@dataclass(frozen=True)
class CertifiedAliasDag:
    """Cycle-free, safety-filtered synonym adjacency index."""

    adjacency: dict[str, tuple[SynonymEdge, ...]]
    detected_cycles: tuple[str, ...]
    pruned_cycle_edges: tuple[str, ...]
    blocked_slips: tuple[SubstitutionBlockSlip, ...]
    alloy_ranks: dict[str, int]


def iterative_tarjan_scc(nodes: list[str], adj: dict[str, list[str]]) -> list[list[str]]:
    """Find strongly connected components iteratively without recursion."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    tarjan_stack: list[str] = []
    sccs: list[list[str]] = []

    for start in sorted(nodes):
        if start in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = [(start, sorted(adj.get(start, ())), 0)]
        indices[start] = index_counter
        lowlink[start] = index_counter
        index_counter += 1
        tarjan_stack.append(start)
        on_stack.add(start)

        while call_stack:
            node, neighbors, pos = call_stack[-1]
            if pos < len(neighbors):
                nxt = neighbors[pos]
                call_stack[-1] = (node, neighbors, pos + 1)
                if nxt not in indices:
                    indices[nxt] = index_counter
                    lowlink[nxt] = index_counter
                    index_counter += 1
                    tarjan_stack.append(nxt)
                    on_stack.add(nxt)
                    call_stack.append((nxt, sorted(adj.get(nxt, ())), 0))
                elif nxt in on_stack:
                    if indices[nxt] < lowlink[node]:
                        lowlink[node] = indices[nxt]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[node] < lowlink[parent]:
                        lowlink[parent] = lowlink[node]
                if lowlink[node] == indices[node]:
                    comp: list[str] = []
                    while True:
                        member = tarjan_stack.pop()
                        on_stack.remove(member)
                        comp.append(member)
                        if member == node:
                            break
                    sccs.append(sorted(comp))
    return sccs


def _collect_nodes_and_adj(edges: list[SynonymEdge]) -> tuple[list[str], dict[str, list[str]]]:
    node_set: set[str] = set()
    adj: dict[str, list[str]] = {}
    for edge in edges:
        node_set.add(edge.src)
        node_set.add(edge.dst)
        adj.setdefault(edge.src, []).append(edge.dst)
    return sorted(node_set), adj


def _is_safety_blocked(
    edge: SynonymEdge,
    alloy_ranks: dict[str, int],
    open_area_tolerance_pct: float,
) -> SubstitutionBlockSlip | None:
    delta = abs(edge.dst_open_pct - edge.src_open_pct)
    if delta > open_area_tolerance_pct:
        return SubstitutionBlockSlip(
            block_code="OPEN_AREA_MISMATCH",
            src=edge.src,
            dst=edge.dst,
            edge_type=edge.edge_type,
            src_open_pct=edge.src_open_pct,
            dst_open_pct=edge.dst_open_pct,
            open_area_delta_pct=delta,
            reason=(
                f"Open-area ratio shift {delta:.2f}% exceeds tolerance {open_area_tolerance_pct:.2f}% "
                f"({edge.src_open_pct:.2f}% -> {edge.dst_open_pct:.2f}%)"
            ),
        )
    if edge.edge_type == "alloy":
        src_rank = alloy_ranks.get(edge.src.upper())
        dst_rank = alloy_ranks.get(edge.dst.upper())
        if src_rank is not None and dst_rank is not None and dst_rank < src_rank:
            return SubstitutionBlockSlip(
                block_code="ALLOY_CORROSION_DOWNGRADE",
                src=edge.src,
                dst=edge.dst,
                edge_type=edge.edge_type,
                src_open_pct=edge.src_open_pct,
                dst_open_pct=edge.dst_open_pct,
                open_area_delta_pct=delta,
                reason=f"Alloy corrosion grade downgrade blocked ({edge.src}[rank={src_rank}] -> {edge.dst}[rank={dst_rank}])",
            )
    return None


def build_certified_dag(
    raw_edges: list[dict[str, Any]],
    alloy_grades: dict[str, dict[str, Any]],
    open_area_tolerance_pct: float = 3.5,
) -> CertifiedAliasDag:
    """Filter unsafe substitutions and break all SCC cycles deterministically."""
    alloy_ranks = {k.upper(): int(v.get("rank", 0)) for k, v in alloy_grades.items()}
    parsed_edges: list[SynonymEdge] = []
    for item in raw_edges:
        weight = float(item.get("weight", 0.5))
        if not math.isfinite(weight) or weight <= 0.0:
            raise AliasGraphError("INVALID_EDGE_WEIGHT", f"Edge weight must be positive finite, got {weight}")
        parsed_edges.append(
            SynonymEdge(
                src=str(item["src"]).strip(),
                dst=str(item["dst"]).strip(),
                weight=min(1.0, weight),
                edge_type=str(item.get("edge_type", "alloy")).strip().lower(),
                src_open_pct=float(item.get("src_open_pct", 34.2)),
                dst_open_pct=float(item.get("dst_open_pct", 34.2)),
            )
        )

    safe_edges: list[SynonymEdge] = []
    blocked_slips: list[SubstitutionBlockSlip] = []
    for edge in parsed_edges:
        slip = _is_safety_blocked(edge, alloy_ranks, open_area_tolerance_pct)
        if slip is not None:
            blocked_slips.append(slip)
        else:
            safe_edges.append(edge)

    detected_cycles: list[str] = []
    pruned_edges: list[str] = []

    # Prune self-loops first.
    non_self_edges: list[SynonymEdge] = []
    for edge in safe_edges:
        if edge.src == edge.dst:
            detected_cycles.append(f"{edge.src} -> {edge.dst}")
            pruned_edges.append(f"{edge.src} -> {edge.dst} (w={edge.weight:.2f})")
            blocked_slips.append(
                SubstitutionBlockSlip(
                    block_code="CYCLIC_EDGE_PRUNED",
                    src=edge.src,
                    dst=edge.dst,
                    edge_type=edge.edge_type,
                    src_open_pct=edge.src_open_pct,
                    dst_open_pct=edge.dst_open_pct,
                    open_area_delta_pct=0.0,
                    reason="Self-referential synonym edge pruned",
                )
            )
        else:
            non_self_edges.append(edge)

    remaining = list(non_self_edges)
    while True:
        nodes, adj = _collect_nodes_and_adj(remaining)
        sccs = iterative_tarjan_scc(nodes, adj)
        cyclic_comps = [comp for comp in sccs if len(comp) > 1]
        if not cyclic_comps:
            break
        for comp in cyclic_comps:
            comp_set = set(comp)
            detected_cycles.append(" <-> ".join(comp))
            intra_edges = [e for e in remaining if e.src in comp_set and e.dst in comp_set]
            if not intra_edges:
                continue
            weakest = min(intra_edges, key=lambda e: (e.weight, e.src, e.dst))
            remaining.remove(weakest)
            pruned_edges.append(f"{weakest.src} -> {weakest.dst} (w={weakest.weight:.2f})")
            blocked_slips.append(
                SubstitutionBlockSlip(
                    block_code="CYCLIC_EDGE_PRUNED",
                    src=weakest.src,
                    dst=weakest.dst,
                    edge_type=weakest.edge_type,
                    src_open_pct=weakest.src_open_pct,
                    dst_open_pct=weakest.dst_open_pct,
                    open_area_delta_pct=abs(weakest.dst_open_pct - weakest.src_open_pct),
                    reason=f"Weakest back-edge pruned to break SCC {comp}",
                )
            )

    adj_map: dict[str, list[SynonymEdge]] = {}
    for edge in remaining:
        adj_map.setdefault(edge.src, []).append(edge)
    frozen_adj = {
        k: tuple(sorted(v, key=lambda e: (-e.weight, e.dst)))
        for k, v in adj_map.items()
    }
    return CertifiedAliasDag(
        adjacency=frozen_adj,
        detected_cycles=tuple(dict.fromkeys(detected_cycles)),
        pruned_cycle_edges=tuple(pruned_edges),
        blocked_slips=tuple(blocked_slips),
        alloy_ranks=alloy_ranks,
    )


def _is_legal_transition(prev_edge_type: str | None, next_edge: SynonymEdge) -> bool:
    """Disallow cross-category jumps (e.g. alloy -> weave) along a single rewrite path."""
    if prev_edge_type is None:
        return True
    return prev_edge_type == next_edge.edge_type


def bounded_beam_rewrite(
    dag: CertifiedAliasDag,
    start_term: str,
    beam_width: int = 4,
    max_depth: int = 4,
    length_norm_alpha: float = 0.65,
) -> list[RewriteBranch]:
    """Run length-normalized, cycle-safe bounded beam search from start_term."""
    if beam_width < 1 or max_depth < 1:
        raise AliasGraphError("INVALID_BEAM_PARAMS", "beam_width and max_depth must be >= 1")

    # Beam tuple: (norm_score, raw_log_score, path, edge_types, seen_nodes)
    beams: list[tuple[float, float, tuple[str, ...], tuple[str, ...], frozenset[str]]] = [
        (0.0, 0.0, (start_term,), (), frozenset({start_term}))
    ]
    completed: list[RewriteBranch] = []

    for _depth in range(max_depth):
        next_candidates: list[tuple[float, float, tuple[str, ...], tuple[str, ...], frozenset[str]]] = []
        for _norm, raw_score, path, etypes, seen in beams:
            tail = path[-1]
            outgoing = dag.adjacency.get(tail, ())
            prev_etype = etypes[-1] if etypes else None
            expanded = False
            for edge in outgoing:
                if edge.dst in seen:
                    continue
                if not _is_legal_transition(prev_etype, edge):
                    continue
                # Prevent immediate A-B-A style n-gram ping-pong.
                if len(path) >= 2 and edge.dst == path[-2]:
                    continue
                step_log = math.log(max(edge.weight, 1e-6))
                new_raw = raw_score + step_log
                new_path = path + (edge.dst,)
                new_etypes = etypes + (edge.edge_type,)
                # Length normalization offsets additive negative log-probabilities so multi-hop
                # canonicalization is not artificially starved by depth-0 identity paths.
                steps = len(new_path) - 1
                norm_score = new_raw / (max(1, steps) ** length_norm_alpha)
                next_candidates.append(
                    (norm_score, new_raw, new_path, new_etypes, seen | {edge.dst})
                )
                expanded = True
            if not expanded and len(path) > 1:
                steps = len(path) - 1
                completed.append(
                    RewriteBranch(
                        path=path,
                        edge_types=etypes,
                        raw_score=raw_score,
                        normalized_score=raw_score / (max(1, steps) ** length_norm_alpha),
                        terminal_term=tail,
                    )
                )
        if not next_candidates:
            break
        next_candidates.sort(key=lambda item: (-item[0], item[2]))
        beams = next_candidates[:beam_width]

    for _norm, raw_score, path, etypes, _seen in beams:
        if len(path) > 1:
            steps = len(path) - 1
            completed.append(
                RewriteBranch(
                    path=path,
                    edge_types=etypes,
                    raw_score=raw_score,
                    normalized_score=raw_score / (max(1, steps) ** length_norm_alpha),
                    terminal_term=path[-1],
                )
            )

    if not completed:
        completed.append(
            RewriteBranch(
                path=(start_term,),
                edge_types=(),
                raw_score=0.0,
                normalized_score=0.0,
                terminal_term=start_term,
            )
        )

    dedup: dict[tuple[str, ...], RewriteBranch] = {}
    for branch in completed:
        if branch.path not in dedup or branch.normalized_score > dedup[branch.path].normalized_score:
            dedup[branch.path] = branch
    result = sorted(dedup.values(), key=lambda b: (-b.normalized_score, -len(b.path), b.path))
    return result[:beam_width]
