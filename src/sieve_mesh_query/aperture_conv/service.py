"""Public facade for Tyler/ASTM/ISO aperture conversion and open-area calculation."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

from sieve_mesh_query.aperture_conv.contracts import (
    ApertureConversionError,
    ApertureSpec,
    DeckThroughputPlan,
)
from sieve_mesh_query.aperture_conv.tyler_iso_calc import (
    Q2,
    compute_open_area_decimal,
    interpolate_by_mesh,
    interpolate_by_micron,
    largest_remainder_allocate,
    load_standards_config,
)


class ApertureConversionService:
    """Converts mesh/micron sieve descriptors into deterministic open-area metrics."""

    def __init__(self, standards_path: Path | None = None) -> None:
        self._table, self._weave_factors = load_standards_config(standards_path)

    def resolve_weave_factor(self, weave_pattern: str) -> tuple[str, Decimal]:
        key = weave_pattern.strip()
        if key in self._weave_factors:
            return key, self._weave_factors[key]
        lowered = key.lower()
        for name, factor in self._weave_factors.items():
            if name.lower() == lowered:
                return name, factor
        return "plain_weave", self._weave_factors["plain_weave"]

    def convert(
        self,
        mesh_count: float | None = None,
        aperture_um: float | None = None,
        wire_diameter_um: float | None = None,
        weave_pattern: str = "plain_weave",
    ) -> ApertureSpec:
        if mesh_count is None and aperture_um is None:
            raise ApertureConversionError("MISSING_SIZE_SPEC", "Either mesh_count or aperture_um must be supplied")

        canon_weave, weave_factor = self.resolve_weave_factor(weave_pattern)
        warning: str | None = None

        if mesh_count is not None:
            tyler, astm, w_um, d_um, interp = interpolate_by_mesh(self._table, mesh_count)
            if aperture_um is not None:
                ref_w = float(w_um)
                rel_diff = abs(aperture_um - ref_w) / max(ref_w, 1e-6)
                if rel_diff > 0.12:
                    warning = f"MESH_MICRON_CONFLICT:{mesh_count:g}mesh~{ref_w:g}um!= {aperture_um:g}um"
        else:
            assert aperture_um is not None
            tyler, astm, w_um, d_um, interp = interpolate_by_micron(self._table, aperture_um)

        if wire_diameter_um is not None:
            d_um = Decimal(f"{wire_diameter_um:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN)

        open_pct = compute_open_area_decimal(w_um, d_um, weave_factor)
        return ApertureSpec(
            tyler_mesh=tyler,
            astm_mesh=astm,
            aperture_um=w_um,
            wire_diameter_um=d_um,
            weave_pattern=canon_weave,
            weave_factor=weave_factor,
            open_area_pct=open_pct,
            interpolated=interp,
            consistency_warning=warning,
        )

    def allocate_deck_throughput(
        self,
        total_units: int,
        deck_specs: list[tuple[str, ApertureSpec]],
    ) -> DeckThroughputPlan:
        if not deck_specs:
            raise ApertureConversionError("EMPTY_DECK_LIST", "deck_specs cannot be empty")
        names = tuple(name for name, _ in deck_specs)
        weights = tuple(spec.open_area_pct for _, spec in deck_specs)
        allocations = largest_remainder_allocate(total_units, weights)
        return DeckThroughputPlan(
            total_units=total_units,
            deck_names=names,
            allocations=allocations,
            open_area_weights=weights,
            diagnostics=(f"CONSERVED_SUM:{sum(allocations)}=={total_units}",),
        )
