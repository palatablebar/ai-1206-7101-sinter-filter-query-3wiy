"""High-chloride and hot-acid corrosion gating with UTC half-open [start, end) windows."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sinter_filter_query.chloride_gate.contracts import (
    CorrosionRule,
    GateDecision,
    InvalidPolicyWindowError,
    PolicyWindowConflictError,
    WindowOverlapConflict,
)

DEFAULT_HIGH_CORROSION_ALLOYS: tuple[str, ...] = ("Ti-GR2", "Hastelloy-C276", "Monel-400")


class ChlorideGateService:
    """Enforces alloy substitution safety under chloride SCC and strong-acid regimes."""

    def __init__(self) -> None:
        self._compiled_rules_cache: dict[
            str, tuple[tuple[tuple[CorrosionRule, datetime, datetime], ...], tuple[WindowOverlapConflict, ...]]
        ] = {}
        self._active_config_hash: str = ""
        self._invalidation_count: int = 0

    @staticmethod
    def parse_utc_timestamp(ts_str: str) -> datetime:
        """Parse an ISO-8601 timestamp and normalize to UTC."""
        raw = ts_str.strip()
        if raw.endswith("Z") or raw.endswith("z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise InvalidPolicyWindowError(f"Invalid ISO-8601 timestamp: {ts_str}") from exc
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @staticmethod
    def format_utc(dt: datetime) -> str:
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @classmethod
    def _parse_rule(cls, raw: CorrosionRule | dict[str, Any]) -> tuple[CorrosionRule, datetime, datetime]:
        if isinstance(raw, CorrosionRule):
            rule = raw
        else:
            rule = CorrosionRule(
                rule_id=str(raw["rule_id"]),
                domain=str(raw["domain"]),
                blocked_alloys=tuple(str(a) for a in raw.get("blocked_alloys", ())),
                required_alloys=tuple(str(a) for a in raw.get("required_alloys", ())),
                min_chloride_ppm=float(raw.get("min_chloride_ppm", 0.0)),
                min_temp_c=float(raw.get("min_temp_c", -273.15)),
                max_ph=float(raw.get("max_ph", 14.0)),
                effective_start_utc=str(raw["effective_start_utc"]),
                effective_end_utc=str(raw["effective_end_utc"]),
                priority=int(raw.get("priority", 50)),
                reason_code=str(raw.get("reason_code", "CORROSION_POLICY_BLOCK")),
            )
        start_dt = cls.parse_utc_timestamp(rule.effective_start_utc)
        end_dt = cls.parse_utc_timestamp(rule.effective_end_utc)
        if end_dt <= start_dt:
            raise InvalidPolicyWindowError(
                f"Rule {rule.rule_id} has invalid half-open window [{rule.effective_start_utc}, {rule.effective_end_utc})"
            )
        return rule, start_dt, end_dt

    @classmethod
    def detect_window_overlaps(
        cls,
        parsed_rules: list[tuple[CorrosionRule, datetime, datetime]],
    ) -> tuple[WindowOverlapConflict, ...]:
        """Detect same-domain overlapping [start, end) windows after UTC normalization."""
        by_domain: dict[str, list[tuple[CorrosionRule, datetime, datetime]]] = {}
        for item in parsed_rules:
            by_domain.setdefault(item[0].domain, []).append(item)

        conflicts: list[WindowOverlapConflict] = []
        for domain, group in sorted(by_domain.items()):
            ordered = sorted(group, key=lambda it: (it[1], it[2], it[0].rule_id))
            for i in range(len(ordered)):
                rule_a, s_a, e_a = ordered[i]
                for j in range(i + 1, len(ordered)):
                    rule_b, s_b, e_b = ordered[j]
                    if s_b >= e_a:
                        break
                    ov_start = max(s_a, s_b)
                    ov_end = min(e_a, e_b)
                    if ov_start < ov_end:
                        conflicts.append(
                            WindowOverlapConflict(
                                domain=domain,
                                rule_a=rule_a.rule_id,
                                rule_b=rule_b.rule_id,
                                overlap_start_utc=cls.format_utc(ov_start),
                                overlap_end_utc=cls.format_utc(ov_end),
                            )
                        )
        return tuple(conflicts)

    def compile_rules(
        self,
        raw_rules: list[CorrosionRule | dict[str, Any]] | tuple[CorrosionRule, ...],
        config_hash: str,
        strict_overlap: bool = False,
    ) -> tuple[tuple[tuple[CorrosionRule, datetime, datetime], ...], tuple[WindowOverlapConflict, ...], bool]:
        """Normalize rule windows to UTC, detect overlaps, and cache by config_hash."""
        if config_hash in self._compiled_rules_cache:
            rules_tuple, conflicts = self._compiled_rules_cache[config_hash]
            if strict_overlap and conflicts:
                raise PolicyWindowConflictError(conflicts)
            return rules_tuple, conflicts, True

        parsed = [self._parse_rule(r) for r in raw_rules]
        parsed.sort(key=lambda item: (-item[0].priority, item[0].rule_id))
        conflicts = self.detect_window_overlaps(parsed)
        if strict_overlap and conflicts:
            raise PolicyWindowConflictError(conflicts)

        frozen = tuple(parsed)
        self._compiled_rules_cache[config_hash] = (frozen, conflicts)
        self._active_config_hash = config_hash
        return frozen, conflicts, False

    def evaluate(
        self,
        candidate_alloys: tuple[str, ...] | list[str],
        chloride_ppm: float | None,
        temp_c: float | None,
        ph: float | None,
        raw_rules: list[CorrosionRule | dict[str, Any]] | tuple[CorrosionRule, ...],
        config_hash: str,
        eval_time_utc: str | None = None,
        strict_overlap: bool = False,
    ) -> GateDecision:
        """Evaluate alloy suitability under active UTC half-open [start, end) corrosion policies."""
        eval_dt = (
            self.parse_utc_timestamp(eval_time_utc)
            if eval_time_utc is not None
            else datetime.now(timezone.utc)
        )
        compiled, conflicts, cache_hit = self.compile_rules(
            raw_rules, config_hash=config_hash, strict_overlap=strict_overlap
        )

        cl_val = 0.0 if chloride_ppm is None else float(chloride_ppm)
        t_val = 25.0 if temp_c is None else float(temp_c)
        ph_val = 7.0 if ph is None else float(ph)

        matched_rules: list[CorrosionRule] = []
        blocked_pool: set[str] = set()
        required_pool: list[str] = []
        reason_codes: list[str] = []

        for rule, start_dt, end_dt in compiled:
            if not (start_dt <= eval_dt < end_dt):
                continue
            if cl_val >= rule.min_chloride_ppm and t_val >= rule.min_temp_c and ph_val <= rule.max_ph:
                matched_rules.append(rule)
                blocked_pool.update(rule.blocked_alloys)
                for req in rule.required_alloys:
                    if req not in required_pool:
                        required_pool.append(req)
                if rule.reason_code not in reason_codes:
                    reason_codes.append(rule.reason_code)

        if conflicts and "OVERLAP_CONFLICT_DETECTED" not in reason_codes:
            reason_codes.append("OVERLAP_CONFLICT_DETECTED")

        safe_required = tuple(a for a in required_pool if a not in blocked_pool)
        if not safe_required and matched_rules:
            safe_required = tuple(a for a in DEFAULT_HIGH_CORROSION_ALLOYS if a not in blocked_pool)

        blocked_candidates = tuple(a for a in candidate_alloys if a in blocked_pool)
        if not candidate_alloys:
            allowed = len(matched_rules) == 0
        else:
            surviving = [a for a in candidate_alloys if a not in blocked_pool]
            allowed = len(blocked_candidates) == 0 and len(surviving) > 0

        if any(r.max_ph <= 2.5 for r in matched_rules):
            severity = "ACID_PITTING"
        elif matched_rules:
            severity = "CRITICAL_SCC"
        elif cl_val >= 100.0 or t_val >= 80.0:
            severity = "ELEVATED"
        else:
            severity = "NOMINAL"

        return GateDecision(
            config_hash=config_hash,
            cache_hit=cache_hit,
            eval_time_utc=self.format_utc(eval_dt),
            allowed=allowed,
            blocked_candidates=blocked_candidates,
            recommended_alloys=safe_required if safe_required else DEFAULT_HIGH_CORROSION_ALLOYS,
            matched_rule_ids=tuple(r.rule_id for r in matched_rules),
            reason_codes=tuple(reason_codes),
            overlap_conflicts=conflicts,
            corrosion_severity=severity,
        )

    def invalidate_cache(self, new_config_hash: str | None = None) -> int:
        """Evict compiled rule cache when dictionary/policy edition changes."""
        evicted = len(self._compiled_rules_cache)
        self._compiled_rules_cache.clear()
        if new_config_hash is not None:
            self._active_config_hash = new_config_hash
        self._invalidation_count += 1
        return evicted

    def cache_status(self) -> dict[str, Any]:
        return {
            "active_config_hash": self._active_config_hash,
            "compiled_rule_sets": len(self._compiled_rules_cache),
            "invalidation_count": self._invalidation_count,
        }
