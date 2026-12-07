"""Unit tests for iterative Tarjan SCC cycle-breaking, beam search, and mismatch blocking."""

from __future__ import annotations

import unittest

from sieve_mesh_query.wire_alias_dag import (
    AliasGraphError,
    WireAliasDagService,
)


class TestWireAliasDag(unittest.TestCase):
    def setUp(self) -> None:
        self.service = WireAliasDagService(open_area_tolerance_pct=3.5, beam_width=4, max_depth=4)
        self.alloys = {
            "SUS304": {"rank": 20},
            "SUS316L": {"rank": 40},
            "022Cr17Ni12Mo2": {"rank": 40},
            "DUPLEX2205": {"rank": 50},
        }

    def test_iterative_tarjan_breaks_self_loop_and_multi_node_cycle(self) -> None:
        edges = [
            {"src": "316L", "dst": "316L", "weight": 0.99, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "316L", "dst": "SUS316L", "weight": 0.97, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "SUS316L", "dst": "022Cr17Ni12Mo2", "weight": 0.92, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "022Cr17Ni12Mo2", "dst": "SUS316L", "weight": 0.70, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
        ]
        res = self.service.rewrite_terms(["316L"], override_edges=edges, override_alloys=self.alloys)
        self.assertTrue(res.is_dag_certified)
        self.assertGreaterEqual(len(res.detected_cycles), 2)
        self.assertTrue(any("022Cr17Ni12Mo2 -> SUS316L" in item for item in res.pruned_cycle_edges))
        self.assertTrue(any(b.terminal_term == "022Cr17Ni12Mo2" for b in res.canonical_branches))

    def test_deep_1500_node_chain_runs_iteratively_without_recursion_error(self) -> None:
        chain_edges = [
            {
                "src": f"NODE_{i}",
                "dst": f"NODE_{i + 1}",
                "weight": 0.95,
                "edge_type": "alloy",
                "src_open_pct": 34.0,
                "dst_open_pct": 34.0,
            }
            for i in range(1500)
        ]
        chain_edges.append(
            {
                "src": "NODE_1499",
                "dst": "NODE_0",
                "weight": 0.25,
                "edge_type": "alloy",
                "src_open_pct": 34.0,
                "dst_open_pct": 34.0,
            }
        )
        res = self.service.rewrite_terms(["NODE_0"], override_edges=chain_edges, override_alloys={})
        self.assertTrue(res.is_dag_certified)
        self.assertTrue(any("NODE_1499 -> NODE_0" in p for p in res.pruned_cycle_edges))

    def test_open_area_mismatch_edge_is_blocked(self) -> None:
        edges = [
            {"src": "twill_weave", "dst": "dutch_twill", "weight": 0.90, "edge_type": "weave", "src_open_pct": 33.0, "dst_open_pct": 12.3},
            {"src": "twill_weave", "dst": "plain_weave", "weight": 0.85, "edge_type": "weave", "src_open_pct": 33.0, "dst_open_pct": 34.2},
        ]
        res = self.service.rewrite_terms(["twill_weave"], override_edges=edges, override_alloys=self.alloys)
        self.assertTrue(any(s.block_code == "OPEN_AREA_MISMATCH" and s.dst == "dutch_twill" for s in res.blocked_slips))
        self.assertFalse(any("dutch_twill" in b.path for b in res.canonical_branches))
        self.assertTrue(any(b.terminal_term == "plain_weave" for b in res.canonical_branches))

    def test_alloy_corrosion_downgrade_edge_is_blocked(self) -> None:
        edges = [
            {"src": "SUS316L", "dst": "SUS304", "weight": 0.91, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "SUS316L", "dst": "DUPLEX2205", "weight": 0.88, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 33.8},
        ]
        res = self.service.rewrite_terms(["SUS316L"], override_edges=edges, override_alloys=self.alloys)
        self.assertTrue(any(s.block_code == "ALLOY_CORROSION_DOWNGRADE" and s.dst == "SUS304" for s in res.blocked_slips))
        self.assertFalse(any("SUS304" in b.path for b in res.canonical_branches))
        self.assertTrue(any(b.terminal_term == "DUPLEX2205" for b in res.canonical_branches))

    def test_beam_enforces_legal_edge_type_transition_and_length_norm(self) -> None:
        edges = [
            {"src": "316L", "dst": "SUS316L", "weight": 0.98, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 34.2},
            {"src": "SUS316L", "dst": "twill_weave", "weight": 0.99, "edge_type": "weave", "src_open_pct": 34.2, "dst_open_pct": 33.0},
            {"src": "SUS316L", "dst": "DUPLEX2205", "weight": 0.90, "edge_type": "alloy", "src_open_pct": 34.2, "dst_open_pct": 33.8},
        ]
        res = self.service.rewrite_terms(["316L"], override_edges=edges, override_alloys=self.alloys)
        # Illegal cross-category jump alloy -> weave must not appear.
        self.assertFalse(any("twill_weave" in b.path for b in res.canonical_branches))
        multi_hop = next(b for b in res.canonical_branches if b.terminal_term == "DUPLEX2205")
        self.assertGreater(multi_hop.normalized_score, multi_hop.raw_score)

    def test_requested_substitute_triggers_explicit_block_slip(self) -> None:
        res = self.service.rewrite_terms(
            ["SUS316L", "plain_weave"],
            requested_substitute="SUS304",
            mesh_count=200.0,
            override_edges=[],
            override_alloys=self.alloys,
        )
        self.assertTrue(
            any(
                s.block_code == "ALLOY_CORROSION_DOWNGRADE" and s.scope == "REQUESTED_SUBSTITUTE"
                for s in res.blocked_slips
            )
        )

        with self.assertRaises(AliasGraphError):
            self.service.rewrite_terms(
                ["316L"],
                override_edges=[{"src": "316L", "dst": "SUS316L", "weight": -0.5}],
                override_alloys=self.alloys,
            )


if __name__ == "__main__":
    unittest.main()
