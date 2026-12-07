"""Data contracts for sieve aperture conversions and open-area ratio calculations."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


class ApertureConversionError(ValueError):
    """Raised when aperture inputs are non-positive or physically impossible."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class StandardEntry:
    """Reference row aligning Tyler mesh, ASTM E11 mesh, ISO 3310-1 micron, and wire diameter."""

    tyler_mesh: float
    astm_mesh: float
    iso_micron: float
    default_wire_um: float


@dataclass(frozen=True)
class ApertureSpec:
    """Normalized sieve aperture specification with exact Decimal open-area percentage."""

    tyler_mesh: Decimal
    astm_mesh: Decimal
    aperture_um: Decimal
    wire_diameter_um: Decimal
    weave_pattern: str
    weave_factor: Decimal
    open_area_pct: Decimal
    interpolated: bool
    consistency_warning: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "tyler_mesh": str(self.tyler_mesh),
            "astm_mesh": str(self.astm_mesh),
            "aperture_um": str(self.aperture_um),
            "wire_diameter_um": str(self.wire_diameter_um),
            "weave_pattern": self.weave_pattern,
            "weave_factor": str(self.weave_factor),
            "open_area_pct": str(self.open_area_pct),
            "interpolated": self.interpolated,
            "consistency_warning": self.consistency_warning,
        }


@dataclass(frozen=True)
class DeckThroughputPlan:
    """Multi-deck vibrating screen feed allocation conserving exact total throughput."""

    total_units: int
    deck_names: tuple[str, ...]
    allocations: tuple[int, ...]
    open_area_weights: tuple[Decimal, ...]
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_units": self.total_units,
            "deck_names": list(self.deck_names),
            "allocations": list(self.allocations),
            "open_area_weights": [str(w) for w in self.open_area_weights],
            "diagnostics": list(self.diagnostics),
        }
