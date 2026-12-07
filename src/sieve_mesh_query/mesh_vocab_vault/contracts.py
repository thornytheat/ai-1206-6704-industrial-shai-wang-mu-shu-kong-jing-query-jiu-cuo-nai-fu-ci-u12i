"""Data contracts for optimistic-locked dictionary edition storage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class VocabVaultError(ValueError):
    """Raised when vocabulary publish or rollback violates structural invariants."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class VocabEdition:
    """Immutable snapshot of a stored sieve metallurgy & corrosion dictionary edition."""

    version: int
    edition_tag: str
    config_hash: str
    author: str
    change_summary: str
    payload: dict[str, Any]
    is_active: bool
    parent_version: int | None
    created_at_utc: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "edition_tag": self.edition_tag,
            "config_hash": self.config_hash,
            "author": self.author,
            "change_summary": self.change_summary,
            "alloy_count": len(self.payload.get("alloy_grades", {})),
            "edge_count": len(self.payload.get("synonym_edges", [])),
            "rule_count": len(self.payload.get("corrosion_rules", [])),
            "is_active": self.is_active,
            "parent_version": self.parent_version,
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class VocabMutationResult:
    """Result returned by publish or rollback, listing invalidated downstream caches."""

    action: str
    edition: VocabEdition
    previous_version: int
    previous_config_hash: str
    invalidated_modules: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "edition": self.edition.as_dict(),
            "previous_version": self.previous_version,
            "previous_config_hash": self.previous_config_hash,
            "invalidated_modules": list(self.invalidated_modules),
        }
