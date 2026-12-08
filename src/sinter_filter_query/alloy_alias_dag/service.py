"""Tarjan SCC condensation, strict cycle checking, and length-normalized beam search."""

from __future__ import annotations

from collections import deque
from typing import Any

from sinter_filter_query.alloy_alias_dag.contracts import (
    AliasCycleError,
    AliasEdge,
    DagCompilation,
    RewriteCandidate,
    RewriteTreeResult,
    SccComponent,
)


class AlloyAliasDagService:
    """Builds condensed acyclic synonym DAGs and runs config_hash-cached beam search."""

    def __init__(self) -> None:
        self._compiled_cache: dict[tuple[str, bool], DagCompilation] = {}
        self._rewrite_cache: dict[tuple[str, str, int, float, int], RewriteTreeResult] = {}
        self._active_config_hash: str = ""
        self._invalidation_count: int = 0

    @staticmethod
    def _parse_edges(raw_edges: list[dict[str, Any]] | tuple[AliasEdge, ...]) -> list[AliasEdge]:
        parsed: list[AliasEdge] = []
        for item in raw_edges:
            if isinstance(item, AliasEdge):
                parsed.append(item)
            else:
                parsed.append(
                    AliasEdge(
                        source=str(item["source"]).strip(),
                        target=str(item["target"]).strip(),
                        log_prob=float(item.get("log_prob", -0.1)),
                        edge_kind=str(item.get("edge_kind", "alloy_alias")),
                        safety_rank=int(item.get("safety_rank", 50)),
                    )
                )
        return parsed

    @staticmethod
    def _tarjan_scc(nodes: list[str], adj: dict[str, list[AliasEdge]]) -> list[list[str]]:
        """Iterative-safe Tarjan SCC finding strongly connected components."""
        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        sccs: list[list[str]] = []

        for start in sorted(nodes):
            if start in indices:
                continue
            call_stack: list[tuple[str, list[str], int]] = []
            indices[start] = lowlink[start] = index_counter
            index_counter += 1
            stack.append(start)
            on_stack.add(start)
            nbrs = sorted({e.target for e in adj.get(start, [])})
            call_stack.append((start, nbrs, 0))

            while call_stack:
                v, v_nbrs, pos = call_stack[-1]
                if pos < len(v_nbrs):
                    w = v_nbrs[pos]
                    call_stack[-1] = (v, v_nbrs, pos + 1)
                    if w not in indices:
                        indices[w] = lowlink[w] = index_counter
                        index_counter += 1
                        stack.append(w)
                        on_stack.add(w)
                        w_nbrs = sorted({e.target for e in adj.get(w, [])})
                        call_stack.append((w, w_nbrs, 0))
                    elif w in on_stack:
                        lowlink[v] = min(lowlink[v], indices[w])
                else:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        lowlink[parent] = min(lowlink[parent], lowlink[v])
                    if lowlink[v] == indices[v]:
                        comp: list[str] = []
                        while True:
                            w = stack.pop()
                            on_stack.remove(w)
                            comp.append(w)
                            if w == v:
                                break
                        sccs.append(sorted(comp))
        return sccs

    @staticmethod
    def _extract_cycle_path(members: set[str], adj: dict[str, list[AliasEdge]]) -> tuple[str, ...]:
        """Extract a deterministic simple cycle witness within an SCC."""
        start = sorted(members)[0]
        for edge in sorted(adj.get(start, []), key=lambda e: e.target):
            if edge.target == start:
                return (start, start)

        queue: deque[tuple[str, list[str]]] = deque()
        visited: set[str] = set()
        for edge in sorted(adj.get(start, []), key=lambda e: e.target):
            if edge.target in members:
                queue.append((edge.target, [start, edge.target]))
                visited.add(edge.target)
        while queue:
            curr, path = queue.popleft()
            for edge in sorted(adj.get(curr, []), key=lambda e: e.target):
                if edge.target == start:
                    return tuple(path + [start])
                if edge.target in members and edge.target not in visited:
                    visited.add(edge.target)
                    queue.append((edge.target, path + [edge.target]))
        return (start, start)

    @staticmethod
    def _topological_sort(nodes: list[str], condensed: dict[str, tuple[AliasEdge, ...]]) -> tuple[str, ...]:
        indegree: dict[str, int] = {n: 0 for n in nodes}
        for src, edges in condensed.items():
            for edge in edges:
                indegree[edge.target] = indegree.get(edge.target, 0) + 1
        ready = sorted([n for n, deg in indegree.items() if deg == 0])
        queue: deque[str] = deque(ready)
        order: list[str] = []
        while queue:
            curr = queue.popleft()
            order.append(curr)
            next_ready: list[str] = []
            for edge in condensed.get(curr, ()):
                indegree[edge.target] -= 1
                if indegree[edge.target] == 0:
                    next_ready.append(edge.target)
            if next_ready:
                merged = sorted(list(queue) + next_ready)
                queue = deque(merged)
        return tuple(order)

    def compile_dag(
        self,
        raw_edges: list[dict[str, Any]] | tuple[AliasEdge, ...],
        config_hash: str,
        strict_cycle_check: bool = False,
    ) -> DagCompilation:
        """Compile alias edges into a condensed acyclic DAG bound to config_hash."""
        cache_key = (config_hash, strict_cycle_check)
        if cache_key in self._compiled_cache:
            return self._compiled_cache[cache_key]

        edges = self._parse_edges(raw_edges)
        node_set: set[str] = set()
        node_rank: dict[str, int] = {}
        adj: dict[str, list[AliasEdge]] = {}

        for edge in edges:
            node_set.add(edge.source)
            node_set.add(edge.target)
            node_rank[edge.target] = max(node_rank.get(edge.target, 0), edge.safety_rank)
            node_rank.setdefault(edge.source, 0)
            adj.setdefault(edge.source, []).append(edge)

        nodes = sorted(node_set)
        sccs = self._tarjan_scc(nodes, adj)

        rep_map: dict[str, str] = {}
        scc_records: list[SccComponent] = []
        cycle_paths: list[tuple[str, ...]] = []

        for comp in sccs:
            comp_set = set(comp)
            has_self_loop = len(comp) == 1 and any(e.target == comp[0] for e in adj.get(comp[0], []))
            is_cyclic = len(comp) > 1 or has_self_loop
            if is_cyclic:
                cycle = self._extract_cycle_path(comp_set, adj)
                cycle_paths.append(cycle)
                if strict_cycle_check:
                    raise AliasCycleError(cycle)

            rep = sorted(
                comp,
                key=lambda m: (-node_rank.get(m, 0), len(m), m),
            )[0]
            for member in comp:
                rep_map[member] = rep
            if is_cyclic:
                internal = tuple(
                    sorted(
                        (e.source, e.target)
                        for m in comp
                        for e in adj.get(m, [])
                        if e.target in comp_set
                    )
                )
                scc_records.append(
                    SccComponent(
                        representative=rep,
                        members=tuple(comp),
                        internal_edges=internal,
                    )
                )

        condensed_map: dict[tuple[str, str], AliasEdge] = {}
        for edge in edges:
            u = rep_map[edge.source]
            v = rep_map[edge.target]
            if u == v:
                continue
            key = (u, v)
            cand_edge = AliasEdge(
                source=u,
                target=v,
                log_prob=edge.log_prob,
                edge_kind=edge.edge_kind,
                safety_rank=edge.safety_rank,
            )
            if key not in condensed_map or cand_edge.log_prob > condensed_map[key].log_prob:
                condensed_map[key] = cand_edge

        condensed_adj: dict[str, list[AliasEdge]] = {}
        for edge in condensed_map.values():
            condensed_adj.setdefault(edge.source, []).append(edge)

        frozen_adj: dict[str, tuple[AliasEdge, ...]] = {
            src: tuple(sorted(elist, key=lambda e: (-e.log_prob, e.target)))
            for src, elist in sorted(condensed_adj.items())
        }
        condensed_nodes = sorted(set(rep_map.values()))
        topo = self._topological_sort(condensed_nodes, frozen_adj)

        compilation = DagCompilation(
            config_hash=config_hash,
            nodes=tuple(condensed_nodes),
            scc_components=tuple(sorted(scc_records, key=lambda c: c.representative)),
            condensed_edges=frozen_adj,
            topological_order=topo,
            had_cycles=bool(cycle_paths),
            cycle_paths=tuple(cycle_paths),
        )
        self._active_config_hash = config_hash
        self._compiled_cache[cache_key] = compilation
        return compilation

    @staticmethod
    def _length_normalized_score(raw_log_score: float, hop_count: int, alpha: float) -> float:
        penalty = ((5.0 + max(hop_count, 1)) / 6.0) ** alpha
        return round(raw_log_score / penalty, 6)

    def beam_rewrite(
        self,
        source_term: str,
        raw_edges: list[dict[str, Any]] | tuple[AliasEdge, ...],
        config_hash: str,
        beam_width: int = 5,
        length_penalty_alpha: float = 0.65,
        max_hops: int = 4,
        strict_cycle_check: bool = False,
    ) -> RewriteTreeResult:
        """Expand source_term along the condensed DAG with length-normalized beam search."""
        cache_key = (config_hash, source_term, beam_width, round(length_penalty_alpha, 4), max_hops)
        if not strict_cycle_check and cache_key in self._rewrite_cache:
            cached = self._rewrite_cache[cache_key]
            return RewriteTreeResult(
                source_term=cached.source_term,
                config_hash=cached.config_hash,
                cache_hit=True,
                candidates=cached.candidates,
                scc_collapsed_count=cached.scc_collapsed_count,
            )

        compilation = self.compile_dag(raw_edges, config_hash, strict_cycle_check=strict_cycle_check)
        start_node = source_term
        for comp in compilation.scc_components:
            if source_term in comp.members:
                start_node = comp.representative
                break

        beam: list[tuple[tuple[str, ...], float]] = [((start_node,), 0.0)]
        terminals: list[RewriteCandidate] = []

        for _step in range(max_hops):
            next_beam: list[tuple[tuple[str, ...], float]] = []
            for path, score in beam:
                curr = path[-1]
                out_edges = compilation.condensed_edges.get(curr, ())
                if not out_edges:
                    if len(path) > 1:
                        hops = len(path) - 1
                        terminals.append(
                            RewriteCandidate(
                                path=path,
                                canonical_term=curr,
                                raw_log_score=round(score, 6),
                                normalized_score=self._length_normalized_score(
                                    score, hops, length_penalty_alpha
                                ),
                                hop_count=hops,
                            )
                        )
                    continue
                for edge in out_edges:
                    if edge.target in path:
                        continue
                    next_beam.append((path + (edge.target,), score + edge.log_prob))
            if not next_beam:
                break
            next_beam.sort(
                key=lambda item: (
                    -self._length_normalized_score(item[1], len(item[0]) - 1, length_penalty_alpha),
                    item[0][-1],
                )
            )
            beam = next_beam[: max(1, beam_width)]

        for path, score in beam:
            hops = max(0, len(path) - 1)
            if hops > 0 and not any(t.path == path for t in terminals):
                terminals.append(
                    RewriteCandidate(
                        path=path,
                        canonical_term=path[-1],
                        raw_log_score=round(score, 6),
                        normalized_score=self._length_normalized_score(score, hops, length_penalty_alpha),
                        hop_count=hops,
                    )
                )

        if not terminals:
            terminals.append(
                RewriteCandidate(
                    path=(start_node,),
                    canonical_term=start_node,
                    raw_log_score=0.0,
                    normalized_score=0.0,
                    hop_count=0,
                )
            )

        terminals.sort(key=lambda c: (-c.normalized_score, c.hop_count, c.canonical_term))
        result = RewriteTreeResult(
            source_term=source_term,
            config_hash=config_hash,
            cache_hit=False,
            candidates=tuple(terminals[: max(1, beam_width)]),
            scc_collapsed_count=len(compilation.scc_components),
        )
        self._rewrite_cache[cache_key] = result
        return result

    def invalidate_cache(self, new_config_hash: str | None = None) -> int:
        """Evict all cached DAG compilations and rewrite trees upon dictionary edition change."""
        evicted = len(self._compiled_cache) + len(self._rewrite_cache)
        self._compiled_cache.clear()
        self._rewrite_cache.clear()
        if new_config_hash is not None:
            self._active_config_hash = new_config_hash
        self._invalidation_count += 1
        return evicted

    def cache_status(self) -> dict[str, Any]:
        return {
            "active_config_hash": self._active_config_hash,
            "compiled_entries": len(self._compiled_cache),
            "rewrite_entries": len(self._rewrite_cache),
            "invalidation_count": self._invalidation_count,
        }
