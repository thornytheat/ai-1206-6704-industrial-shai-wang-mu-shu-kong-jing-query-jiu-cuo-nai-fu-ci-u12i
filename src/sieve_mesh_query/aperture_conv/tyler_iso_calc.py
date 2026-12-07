"""Deterministic Decimal arithmetic for Tyler/ASTM/ISO aperture and open-area ratio."""

from __future__ import annotations

import json
import math
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

from sieve_mesh_query.aperture_conv.contracts import (
    ApertureConversionError,
    StandardEntry,
)

Q4 = Decimal("0.0001")
Q2 = Decimal("0.01")
HUNDRED = Decimal("100")

DEFAULT_TABLE: tuple[StandardEntry, ...] = (
    StandardEntry(20.0, 20.0, 850.0, 400.0),
    StandardEntry(40.0, 40.0, 425.0, 250.0),
    StandardEntry(60.0, 60.0, 250.0, 160.0),
    StandardEntry(80.0, 80.0, 180.0, 125.0),
    StandardEntry(100.0, 100.0, 150.0, 100.0),
    StandardEntry(120.0, 120.0, 125.0, 90.0),
    StandardEntry(150.0, 140.0, 106.0, 71.0),
    StandardEntry(200.0, 200.0, 75.0, 53.0),
    StandardEntry(250.0, 230.0, 63.0, 45.0),
    StandardEntry(270.0, 270.0, 53.0, 36.0),
    StandardEntry(325.0, 325.0, 45.0, 32.0),
    StandardEntry(400.0, 400.0, 38.0, 25.0),
    StandardEntry(500.0, 500.0, 25.0, 20.0),
)

DEFAULT_WEAVE_FACTORS: dict[str, Decimal] = {
    "plain_weave": Decimal("1.0000"),
    "平纹编织": Decimal("1.0000"),
    "twill_weave": Decimal("0.9650"),
    "斜纹编织": Decimal("0.9650"),
    "dutch_plain": Decimal("0.4200"),
    "dutch_twill": Decimal("0.3600"),
    "sintered_5layer": Decimal("0.5200"),
    "烧结网": Decimal("0.5200"),
}


def load_standards_config(config_path: Path | None) -> tuple[tuple[StandardEntry, ...], dict[str, Decimal]]:
    """Load mesh conversion table and weave open-area factors from JSON config."""
    if config_path is None or not config_path.is_file():
        return DEFAULT_TABLE, dict(DEFAULT_WEAVE_FACTORS)
    data = json.loads(config_path.read_text(encoding="utf-8"))
    rows = tuple(
        StandardEntry(
            tyler_mesh=float(item["tyler_mesh"]),
            astm_mesh=float(item["astm_mesh"]),
            iso_micron=float(item["iso_micron"]),
            default_wire_um=float(item["default_wire_um"]),
        )
        for item in data.get("mesh_table", [])
    )
    factors = dict(DEFAULT_WEAVE_FACTORS)
    for weave_name, meta in (data.get("weave_factors") or {}).items():
        fac = Decimal(str(meta["open_factor"]))
        factors[weave_name] = fac
        for alias in meta.get("cn_aliases", []):
            factors[alias] = fac
    return (rows or DEFAULT_TABLE), factors


def compute_open_area_decimal(
    aperture_um: Decimal,
    wire_diameter_um: Decimal,
    weave_factor: Decimal,
) -> Decimal:
    """Compute open_area_pct = (w / (w + d))^2 * 100 * weave_factor with ROUND_HALF_EVEN."""
    if aperture_um <= Decimal("0") or wire_diameter_um <= Decimal("0"):
        raise ApertureConversionError("NON_POSITIVE_DIMENSION", "aperture_um and wire_diameter_um must be > 0")
    if weave_factor <= Decimal("0") or weave_factor > Decimal("1"):
        raise ApertureConversionError("INVALID_WEAVE_FACTOR", "weave_factor must lie in (0, 1]")
    pitch = aperture_um + wire_diameter_um
    linear_ratio = aperture_um / pitch
    raw_pct = linear_ratio * linear_ratio * HUNDRED * weave_factor
    return raw_pct.quantize(Q4, rounding=ROUND_HALF_EVEN)


def interpolate_by_mesh(
    table: tuple[StandardEntry, ...],
    mesh_count: float,
) -> tuple[Decimal, Decimal, Decimal, Decimal, bool]:
    """Interpolate (tyler, astm, aperture_um, wire_um, interpolated) from sorted mesh rows."""
    if not math.isfinite(mesh_count) or mesh_count <= 0:
        raise ApertureConversionError("INVALID_MESH_COUNT", f"mesh_count must be positive finite, got {mesh_count}")
    ordered = sorted(table, key=lambda r: r.tyler_mesh)
    for row in ordered:
        if abs(row.tyler_mesh - mesh_count) < 1e-9:
            return (
                Decimal(str(row.tyler_mesh)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                Decimal(str(row.astm_mesh)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                Decimal(str(row.iso_micron)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                Decimal(str(row.default_wire_um)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                False,
            )
    if mesh_count < ordered[0].tyler_mesh:
        lo, hi = ordered[0], ordered[1]
    elif mesh_count > ordered[-1].tyler_mesh:
        lo, hi = ordered[-2], ordered[-1]
    else:
        lo, hi = ordered[0], ordered[1]
        for idx in range(len(ordered) - 1):
            if ordered[idx].tyler_mesh <= mesh_count <= ordered[idx + 1].tyler_mesh:
                lo, hi = ordered[idx], ordered[idx + 1]
                break

    span = hi.tyler_mesh - lo.tyler_mesh
    t = (mesh_count - lo.tyler_mesh) / span if span else 0.0
    astm = lo.astm_mesh + t * (hi.astm_mesh - lo.astm_mesh)
    # Log-linear aperture decay matches Tyler sqrt(2) geometric sieve series better than linear.
    log_w = math.log(lo.iso_micron) + t * (math.log(hi.iso_micron) - math.log(lo.iso_micron))
    aperture = math.exp(log_w)
    wire = max(5.0, lo.default_wire_um + t * (hi.default_wire_um - lo.default_wire_um))
    return (
        Decimal(f"{mesh_count:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        Decimal(f"{astm:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        Decimal(f"{aperture:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        Decimal(f"{wire:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        True,
    )


def interpolate_by_micron(
    table: tuple[StandardEntry, ...],
    aperture_um: float,
) -> tuple[Decimal, Decimal, Decimal, Decimal, bool]:
    """Interpolate (tyler, astm, aperture_um, wire_um, interpolated) from ISO micron size."""
    if not math.isfinite(aperture_um) or aperture_um <= 0:
        raise ApertureConversionError("INVALID_APERTURE_UM", f"aperture_um must be positive finite, got {aperture_um}")
    ordered = sorted(table, key=lambda r: r.iso_micron)
    for row in ordered:
        if abs(row.iso_micron - aperture_um) < 1e-9:
            return (
                Decimal(str(row.tyler_mesh)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                Decimal(str(row.astm_mesh)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                Decimal(str(row.iso_micron)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                Decimal(str(row.default_wire_um)).quantize(Q2, rounding=ROUND_HALF_EVEN),
                False,
            )
    if aperture_um < ordered[0].iso_micron:
        lo, hi = ordered[0], ordered[1]
    elif aperture_um > ordered[-1].iso_micron:
        lo, hi = ordered[-2], ordered[-1]
    else:
        lo, hi = ordered[0], ordered[1]
        for idx in range(len(ordered) - 1):
            if ordered[idx].iso_micron <= aperture_um <= ordered[idx + 1].iso_micron:
                lo, hi = ordered[idx], ordered[idx + 1]
                break
    span = math.log(hi.iso_micron) - math.log(lo.iso_micron)
    t = (math.log(aperture_um) - math.log(lo.iso_micron)) / span if span else 0.0
    tyler = max(1.0, lo.tyler_mesh + t * (hi.tyler_mesh - lo.tyler_mesh))
    astm = max(1.0, lo.astm_mesh + t * (hi.astm_mesh - lo.astm_mesh))
    wire = max(5.0, lo.default_wire_um + t * (hi.default_wire_um - lo.default_wire_um))
    return (
        Decimal(f"{tyler:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        Decimal(f"{astm:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        Decimal(f"{aperture_um:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        Decimal(f"{wire:.4f}").quantize(Q2, rounding=ROUND_HALF_EVEN),
        True,
    )


def largest_remainder_allocate(total_units: int, weights: tuple[Decimal, ...]) -> tuple[int, ...]:
    """Allocate integer throughput units across sieve decks conserving exact total."""
    if total_units < 0:
        raise ApertureConversionError("NEGATIVE_THROUGHPUT", "total_units must be >= 0")
    if not weights:
        raise ApertureConversionError("EMPTY_DECK_LIST", "weights cannot be empty")
    total_weight = sum(weights, Decimal("0"))
    if total_weight <= Decimal("0"):
        raise ApertureConversionError("ZERO_TOTAL_WEIGHT", "sum of open-area weights must be > 0")

    exact_shares = [(Decimal(total_units) * w) / total_weight for w in weights]
    floors = [int(share) for share in exact_shares]
    remainders = [(exact_shares[i] - Decimal(floors[i]), -i, i) for i in range(len(weights))]
    deficit = total_units - sum(floors)
    remainders.sort(reverse=True)
    for step in range(deficit):
        _, _, idx = remainders[step]
        floors[idx] += 1
    return tuple(floors)
