"""Data contracts for chloride_gate."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class InvalidPolicyWindowError(ValueError):
    """Raised when a policy effective window has invalid timestamps or end <= start."""


class PolicyWindowConflictError(ValueError):
    """Raised in strict mode when two rules in the same domain have overlapping UTC windows."""

    def __init__(self, conflicts: tuple["WindowOverlapConflict", ...]) -> None:
        self.conflicts = conflicts
        details = "; ".join(
            f"{c.domain}:{c.rule_a}<->{c.rule_b}[{c.overlap_start_utc},{c.overlap_end_utc})"
            for c in conflicts
        )
        super().__init__(f"Overlapping policy windows detected: {details}")


@dataclass(frozen=True)
class CorrosionRule:
    """Corrosion-gating policy rule bounded by a UTC half-open [start, end) window."""

    rule_id: str
    domain: str
    blocked_alloys: tuple[str, ...]
    required_alloys: tuple[str, ...]
    min_chloride_ppm: float
    min_temp_c: float
    max_ph: float
    effective_start_utc: str
    effective_end_utc: str
    priority: int
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "domain": self.domain,
            "blocked_alloys": list(self.blocked_alloys),
            "required_alloys": list(self.required_alloys),
            "min_chloride_ppm": self.min_chloride_ppm,
            "min_temp_c": self.min_temp_c,
            "max_ph": self.max_ph,
            "effective_start_utc": self.effective_start_utc,
            "effective_end_utc": self.effective_end_utc,
            "priority": self.priority,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class WindowOverlapConflict:
    """Explicit record of an overlapping half-open window pair in the same domain."""

    domain: str
    rule_a: str
    rule_b: str
    overlap_start_utc: str
    overlap_end_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "rule_a": self.rule_a,
            "rule_b": self.rule_b,
            "overlap_start_utc": self.overlap_start_utc,
            "overlap_end_utc": self.overlap_end_utc,
        }


@dataclass(frozen=True)
class GateDecision:
    """Outcome of chloride stress-corrosion and strong-acid alloy substitution check."""

    config_hash: str
    cache_hit: bool
    eval_time_utc: str
    allowed: bool
    blocked_candidates: tuple[str, ...]
    recommended_alloys: tuple[str, ...]
    matched_rule_ids: tuple[str, ...]
    reason_codes: tuple[str, ...]
    overlap_conflicts: tuple[WindowOverlapConflict, ...]
    corrosion_severity: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "eval_time_utc": self.eval_time_utc,
            "allowed": self.allowed,
            "blocked_candidates": list(self.blocked_candidates),
            "recommended_alloys": list(self.recommended_alloys),
            "matched_rule_ids": list(self.matched_rule_ids),
            "reason_codes": list(self.reason_codes),
            "overlap_conflicts": [c.to_dict() for c in self.overlap_conflicts],
            "corrosion_severity": self.corrosion_severity,
        }
