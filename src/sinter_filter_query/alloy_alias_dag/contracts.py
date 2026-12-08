"""Data contracts for alloy_alias_dag."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class AliasCycleError(ValueError):
    """Raised in strict mode when an alias graph contains a directed cycle."""

    def __init__(self, cycle_path: tuple[str, ...]) -> None:
        self.cycle_path = cycle_path
        super().__init__(f"Directed cycle detected in alias graph: {' -> '.join(cycle_path)}")


@dataclass(frozen=True)
class AliasEdge:
    """Directed synonym or pore-equivalence rewrite edge."""

    source: str
    target: str
    log_prob: float
    edge_kind: str
    safety_rank: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "log_prob": self.log_prob,
            "edge_kind": self.edge_kind,
            "safety_rank": self.safety_rank,
        }


@dataclass(frozen=True)
class SccComponent:
    """Tarjan strongly connected component collapsed into one canonical representative."""

    representative: str
    members: tuple[str, ...]
    internal_edges: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "representative": self.representative,
            "members": list(self.members),
            "internal_edges": [list(pair) for pair in self.internal_edges],
        }


@dataclass(frozen=True)
class DagCompilation:
    """Condensed acyclic rewrite graph bound to a specific dictionary config_hash."""

    config_hash: str
    nodes: tuple[str, ...]
    scc_components: tuple[SccComponent, ...]
    condensed_edges: dict[str, tuple[AliasEdge, ...]]
    topological_order: tuple[str, ...]
    had_cycles: bool
    cycle_paths: tuple[tuple[str, ...], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "nodes": list(self.nodes),
            "scc_components": [c.to_dict() for c in self.scc_components],
            "topological_order": list(self.topological_order),
            "had_cycles": self.had_cycles,
            "cycle_paths": [list(cp) for cp in self.cycle_paths],
        }


@dataclass(frozen=True)
class RewriteCandidate:
    """Single length-normalized beam-search rewrite path over the condensed DAG."""

    path: tuple[str, ...]
    canonical_term: str
    raw_log_score: float
    normalized_score: float
    hop_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": list(self.path),
            "canonical_term": self.canonical_term,
            "raw_log_score": self.raw_log_score,
            "normalized_score": self.normalized_score,
            "hop_count": self.hop_count,
        }


@dataclass(frozen=True)
class RewriteTreeResult:
    """Result of beam-search rewrite expansion with config_hash cache status."""

    source_term: str
    config_hash: str
    cache_hit: bool
    candidates: tuple[RewriteCandidate, ...]
    scc_collapsed_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_term": self.source_term,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "candidates": [c.to_dict() for c in self.candidates],
            "scc_collapsed_count": self.scc_collapsed_count,
        }
