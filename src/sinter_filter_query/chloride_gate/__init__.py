"""Public facade for chloride_gate."""

from __future__ import annotations

from sinter_filter_query.chloride_gate.contracts import (
    CorrosionRule,
    GateDecision,
    InvalidPolicyWindowError,
    PolicyWindowConflictError,
    WindowOverlapConflict,
)
from sinter_filter_query.chloride_gate.service import ChlorideGateService

__all__ = [
    "ChlorideGateService",
    "CorrosionRule",
    "GateDecision",
    "InvalidPolicyWindowError",
    "PolicyWindowConflictError",
    "WindowOverlapConflict",
]
