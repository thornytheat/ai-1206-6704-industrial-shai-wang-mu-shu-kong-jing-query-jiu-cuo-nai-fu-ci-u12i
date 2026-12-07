"""Data contracts for offset-preserving powder sieve query tokenization."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TokenKind(str, Enum):
    """Semantic categories recognized inside industrial powder screening queries."""

    MESH_COUNT = "MESH_COUNT"
    APERTURE_UM = "APERTURE_UM"
    ALLOY_GRADE = "ALLOY_GRADE"
    WEAVE_PATTERN = "WEAVE_PATTERN"
    MEDIUM_TERM = "MEDIUM_TERM"
    NOISE_OR_OOD = "NOISE_OR_OOD"


class TokenParseError(ValueError):
    """Raised on structurally empty or invalid raw query inputs."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class SieveToken:
    """Single parsed token retaining exact original character and UTF-8 byte spans."""

    kind: TokenKind
    canonical_text: str
    raw_slice: str
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    numeric_value: float | None = None
    unit: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "canonical_text": self.canonical_text,
            "raw_slice": self.raw_slice,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "numeric_value": self.numeric_value,
            "unit": self.unit,
        }


@dataclass(frozen=True)
class ParsedSieveQuery:
    """Structured parse output with domain coverage ratio and extracted slot values."""

    raw_query: str
    normalized_query: str
    tokens: tuple[SieveToken, ...]
    mesh_counts: tuple[float, ...] = ()
    apertures_um: tuple[float, ...] = ()
    alloys: tuple[str, ...] = ()
    weaves: tuple[str, ...] = ()
    domain_token_ratio: float = 0.0
    zero_width_stripped: int = 0
    fullwidth_folded: int = 0
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "tokens": [tok.as_dict() for tok in self.tokens],
            "mesh_counts": list(self.mesh_counts),
            "apertures_um": list(self.apertures_um),
            "alloys": list(self.alloys),
            "weaves": list(self.weaves),
            "domain_token_ratio": round(self.domain_token_ratio, 6),
            "zero_width_stripped": self.zero_width_stripped,
            "fullwidth_folded": self.fullwidth_folded,
            "diagnostics": list(self.diagnostics),
        }
