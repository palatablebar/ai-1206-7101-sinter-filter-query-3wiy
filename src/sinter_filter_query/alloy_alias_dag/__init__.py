"""Public facade for alloy_alias_dag."""

from __future__ import annotations

from sinter_filter_query.alloy_alias_dag.contracts import (
    AliasCycleError,
    AliasEdge,
    DagCompilation,
    RewriteCandidate,
    RewriteTreeResult,
    SccComponent,
)
from sinter_filter_query.alloy_alias_dag.service import AlloyAliasDagService

__all__ = [
    "AliasCycleError",
    "AliasEdge",
    "AlloyAliasDagService",
    "DagCompilation",
    "RewriteCandidate",
    "RewriteTreeResult",
    "SccComponent",
]
