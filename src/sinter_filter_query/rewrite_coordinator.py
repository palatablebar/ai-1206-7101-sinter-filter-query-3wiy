"""End-to-end orchestration coordinator across all eight sintered filter query modules."""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from sinter_filter_query.alloy_alias_dag import AlloyAliasDagService
from sinter_filter_query.chloride_gate import ChlorideGateService
from sinter_filter_query.filter_eval_probe import FilterEvalProbeService
from sinter_filter_query.filter_logit_cal import (
    CalibratorConfig,
    FilterLogitCalService,
    SkuLogitInput,
)
from sinter_filter_query.media_dict_vault import MediaDictVaultService, PublishRequest
from sinter_filter_query.mesh_query_lexer import LexerConfig, MeshQueryLexerService
from sinter_filter_query.pore_micron_norm import PoreMicronNormService
from sinter_filter_query.sinter_audit_log import SinterAuditLogService
from sinter_filter_query.sinter_wal_vault import SinterWalVault
from sinter_filter_query.sourcing_selection import (
    CaseAlreadyConfirmedError,
    CaseNotFoundError,
    SourcingSelectionService,
)


def default_project_root() -> Path:
    """Resolve the repository root containing configs/ and sample_data/."""
    here = Path(__file__).resolve()
    for candidate in (here.parents[2], Path.cwd()):
        if (candidate / "configs" / "sinter_policy.json").is_file():
            return candidate
    return Path.cwd()


class RewriteCoordinator:
    """Coordinates query lexing, micron norm, DAG rewrite, corrosion gate, calibration, and audit."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        catalog_path: str | Path | None = None,
    ) -> None:
        root = default_project_root()
        resolved_db = db_path or os.environ.get("SINTER_DB_PATH") or "/tmp/sinter_filter_query.sqlite"
        resolved_policy = Path(
            policy_path or os.environ.get("SINTER_POLICY_PATH") or (root / "configs" / "sinter_policy.json")
        )
        resolved_catalog = Path(
            catalog_path
            or os.environ.get("SINTER_CATALOG_PATH")
            or (root / "configs" / "media_seed_catalog.json")
        )
        if not resolved_policy.is_absolute():
            resolved_policy = root / resolved_policy
        if not resolved_catalog.is_absolute():
            resolved_catalog = root / resolved_catalog

        self.root = root
        self.policy = json.loads(resolved_policy.read_text(encoding="utf-8"))
        seed_catalog = json.loads(resolved_catalog.read_text(encoding="utf-8"))

        lexer_cfg = self.policy.get("lexer", {})
        self.lexer = MeshQueryLexerService(
            LexerConfig(
                strip_bom=bool(lexer_cfg.get("strip_bom", True)),
                strip_cf=bool(lexer_cfg.get("strip_cf", True)),
                apply_nfkc=bool(lexer_cfg.get("apply_nfkc", True)),
                fold_ascii_case=bool(lexer_cfg.get("fold_ascii_case", True)),
            )
        )
        self.micron_norm = PoreMicronNormService(seed_catalog.get("mesh_micron_table"))
        self.alloy_dag = AlloyAliasDagService()
        self.chloride_gate = ChlorideGateService()

        cal_cfg = self.policy.get("logit_calibration", {})
        self.logit_cal = FilterLogitCalService(
            CalibratorConfig(
                temperature=float(cal_cfg.get("temperature", 1.45)),
                ood_energy_threshold=float(cal_cfg.get("ood_energy_threshold", -2.25)),
                min_confidence=float(cal_cfg.get("min_confidence", 0.42)),
                max_abs_logit=float(cal_cfg.get("max_abs_logit", 500.0)),
            )
        )

        self.wal_vault = SinterWalVault(resolved_db)
        self.audit_log = SinterAuditLogService(self.wal_vault)
        self.dict_vault = MediaDictVaultService(
            vault=self.wal_vault,
            alloy_dag_service=self.alloy_dag,
            chloride_gate_service=self.chloride_gate,
            audit_log_service=self.audit_log,
        )
        eval_ks = tuple(int(k) for k in self.policy.get("eval_defaults", {}).get("k_values", [1, 3, 5]))
        self.eval_probe = FilterEvalProbeService(default_k_values=eval_ks)

        sourcing_cfg = self.policy.get("sourcing_selection", {})
        self.sourcing_selection = SourcingSelectionService(
            vault=self.wal_vault,
            micron_norm=self.micron_norm,
            audit_log=self.audit_log,
            conflict_threshold=float(sourcing_cfg.get("conflict_threshold_ratio", 1.15)),
            match_band_pct=float(sourcing_cfg.get("match_band_pct", 0.30)),
        )

        self.dict_vault.seed_if_empty(
            payload=seed_catalog,
            edition_tag=str(seed_catalog.get("edition_tag", "seed-2026Q4")),
            author=str(seed_catalog.get("author", "system-seed")),
        )

    def normalize_query(self, raw_query: str) -> dict[str, Any]:
        """Run lexing and micron/mesh/condition normalization without ranking."""
        lex_res = self.lexer.tokenize(raw_query)
        norm_spec = self.micron_norm.normalize(lex_res.cleaned_text)
        return {
            "lex": lex_res.to_dict(),
            "offset_roundtrip_ok": self.lexer.verify_offset_roundtrip(lex_res),
            "normalized": norm_spec.to_dict(),
        }

    def check_chloride(
        self,
        candidate_alloys: list[str] | tuple[str, ...],
        chloride_ppm: float | None = None,
        temp_c: float | None = None,
        ph: float | None = None,
        eval_time_utc: str | None = None,
        strict_overlap: bool = False,
        override_rules: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Run corrosion gating check against active rules and config_hash."""
        edition = self.dict_vault.get_active_edition()
        rules = override_rules if override_rules is not None else self.policy.get("chloride_rules", [])
        decision = self.chloride_gate.evaluate(
            candidate_alloys=tuple(candidate_alloys),
            chloride_ppm=chloride_ppm,
            temp_c=temp_c,
            ph=ph,
            raw_rules=rules,
            config_hash=edition.config_hash,
            eval_time_utc=eval_time_utc,
            strict_overlap=strict_overlap,
        )
        return decision.to_dict()

    def process_query(
        self,
        raw_query: str,
        eval_time_utc: str | None = None,
        beam_width: int | None = None,
        strict_cycle: bool | None = None,
    ) -> dict[str, Any]:
        """Execute full query rewrite, corrosion gating, calibrated ranking, and audit logging."""
        edition = self.dict_vault.get_active_edition()
        payload = edition.payload
        beam_cfg = self.policy.get("beam_search", {})
        bw = int(beam_width if beam_width is not None else beam_cfg.get("beam_width", 5))
        alpha = float(beam_cfg.get("length_penalty_alpha", 0.65))
        max_hops = int(beam_cfg.get("max_hops", 4))
        strict_c = bool(strict_cycle if strict_cycle is not None else beam_cfg.get("strict_cycle_check", False))

        lex_res = self.lexer.tokenize(raw_query)
        norm_spec = self.micron_norm.normalize(lex_res.cleaned_text)

        edges = payload.get("alloy_synonyms", [])
        rewrite_terms: list[str] = []
        for tok in lex_res.tokens:
            if tok.kind in {"ALLOY_TERM", "MESH_SPEC", "FORM_TERM"}:
                rewrite_terms.append(tok.normalized)
        for alloy in norm_spec.alloy_candidates:
            if alloy not in rewrite_terms:
                rewrite_terms.append(alloy)

        rewrites = [
            self.alloy_dag.beam_rewrite(
                source_term=term,
                raw_edges=edges,
                config_hash=edition.config_hash,
                beam_width=bw,
                length_penalty_alpha=alpha,
                max_hops=max_hops,
                strict_cycle_check=strict_c,
            ).to_dict()
            for term in rewrite_terms
        ]

        canonical_alloys: list[str] = list(norm_spec.alloy_candidates)
        for rw in rewrites:
            for cand in rw["candidates"]:
                cterm = cand["canonical_term"]
                if cterm in {"Ti-GR2", "Hastelloy-C276", "Monel-400", "SS316L", "SS304"} and cterm not in canonical_alloys:
                    canonical_alloys.append(cterm)

        gate = self.chloride_gate.evaluate(
            candidate_alloys=tuple(canonical_alloys),
            chloride_ppm=norm_spec.operating_chloride_ppm,
            temp_c=norm_spec.operating_temp_c,
            ph=norm_spec.operating_ph,
            raw_rules=self.policy.get("chloride_rules", []),
            config_hash=edition.config_hash,
            eval_time_utc=eval_time_utc,
            strict_overlap=False,
        )

        has_domain_signal = bool(
            norm_spec.micron_specs
            or canonical_alloys
            or norm_spec.operating_chloride_ppm is not None
            or norm_spec.operating_ph is not None
        )
        sku_rows = payload.get("sku_index", [])
        logit_inputs: list[SkuLogitInput] = []

        if not has_domain_signal:
            for row in sku_rows[:4]:
                logit_inputs.append(
                    SkuLogitInput(
                        sku_id=str(row["sku_id"]),
                        alloy=str(row["alloy"]),
                        micron_um=float(row["micron_um"]),
                        raw_logit=-3.2,
                    )
                )
        else:
            allowed_alloys = set(gate.recommended_alloys) if not gate.allowed else set(canonical_alloys)
            if not allowed_alloys:
                allowed_alloys = set(gate.recommended_alloys)
            blocked_set = set(gate.blocked_candidates)
            target_um = norm_spec.primary_micron_um

            for row in sku_rows:
                alloy = str(row["alloy"])
                if alloy in blocked_set or (gate.matched_rule_ids and alloy in {"SS304", "SS316L"}):
                    continue
                score = float(row.get("base_logit", 3.5))
                if alloy in allowed_alloys:
                    score += 3.2
                elif alloy in gate.recommended_alloys:
                    score += 1.4
                else:
                    score -= 2.2
                sku_um = float(row["micron_um"])
                if target_um is not None and target_um > 0.0:
                    dist = abs(math.log(max(sku_um, 0.1) / max(target_um, 0.1)))
                    score += max(-2.5, 3.0 - 2.6 * dist)
                if str(row.get("form")) == norm_spec.media_form:
                    score += 1.2
                logit_inputs.append(
                    SkuLogitInput(
                        sku_id=str(row["sku_id"]),
                        alloy=alloy,
                        micron_um=sku_um,
                        raw_logit=round(score, 6),
                    )
                )

        cal_res = self.logit_cal.calibrate(logit_inputs, config_hash=edition.config_hash)
        audit_rec = self.audit_log.append_event(
            event_type="QUERY_REWRITE",
            config_hash=edition.config_hash,
            payload={
                "raw_query": raw_query,
                "active_version": edition.version,
                "gate_allowed": gate.allowed,
                "ood_rejected": cal_res.is_ood_rejected,
                "top_sku": cal_res.candidates[0].sku_id if (cal_res.candidates and not cal_res.is_ood_rejected) else None,
            },
        )

        return {
            "active_version": edition.version,
            "config_hash": edition.config_hash,
            "lex": lex_res.to_dict(),
            "offset_roundtrip_ok": self.lexer.verify_offset_roundtrip(lex_res),
            "normalized": norm_spec.to_dict(),
            "rewrites": rewrites,
            "chloride_gate": gate.to_dict(),
            "calibration": cal_res.to_dict(),
            "audit_entry": audit_rec.to_dict(),
        }

    def publish_edition(
        self,
        expected_version: int,
        edition_tag: str,
        payload: dict[str, Any],
        author: str = "operator",
        canary_pct: int = 100,
    ) -> dict[str, Any]:
        """Publish a new dictionary edition and log the transition in the SHA-256 audit chain."""
        res = self.dict_vault.publish_edition(
            PublishRequest(
                expected_version=expected_version,
                edition_tag=edition_tag,
                payload=payload,
                author=author,
                canary_pct=canary_pct,
            )
        )
        self.audit_log.append_event(
            event_type="EDITION_PUBLISH",
            config_hash=res.config_hash,
            payload={
                "active_version": res.active_version,
                "previous_version": res.previous_version,
                "edition_tag": edition_tag,
                "canary_pct": canary_pct,
                "invalidated_modules": res.invalidated_modules,
            },
        )
        return res.to_dict()

    def rollback_edition(
        self, expected_version: int, target_version: int, author: str = "operator"
    ) -> dict[str, Any]:
        """Roll back to a prior edition and broadcast cache invalidation."""
        res = self.dict_vault.rollback_edition(
            expected_version=expected_version,
            target_version=target_version,
            author=author,
        )
        self.audit_log.append_event(
            event_type="EDITION_ROLLBACK",
            config_hash=res.config_hash,
            payload={
                "active_version": res.active_version,
                "target_version": target_version,
                "invalidated_modules": res.invalidated_modules,
            },
        )
        return res.to_dict()

    def run_eval_probe(
        self,
        raw_cases: list[dict[str, Any]] | None = None,
        k_values: list[int] | None = None,
    ) -> dict[str, Any]:
        """Run offline retrieval evaluation on provided cases or sample_data/eval_queries_mixed.json."""
        if raw_cases is None:
            sample_path = self.root / "sample_data" / "eval_queries_mixed.json"
            raw_cases = json.loads(sample_path.read_text(encoding="utf-8"))
        summary = self.eval_probe.evaluate_suite(raw_cases, k_values=k_values)
        return summary.to_dict()

    def get_audit_chain(self) -> dict[str, Any]:
        """Return full audit records and SHA-256 chain verification result."""
        records = self.audit_log.list_records()
        verification = self.audit_log.verify_chain(records)
        return {
            "verification": verification.to_dict(),
            "records": [r.to_dict() for r in records],
        }

    def _extract_claims_from_inquiry(self, raw_inquiry: str) -> tuple[list[dict[str, Any]], str, tuple[str, ...]]:
        """Run lexer + micron normalization to derive structured precision claims from raw text."""
        lex_res = self.lexer.tokenize(raw_inquiry)
        norm_spec = self.micron_norm.normalize(lex_res.cleaned_text)
        claims: list[dict[str, Any]] = []
        for index, conv in enumerate(norm_spec.micron_specs, start=1):
            kind = "micron" if conv.source_unit.startswith("micron") else "mesh"
            claims.append(
                {
                    "claim_id": f"{kind}-{index}",
                    "kind": kind,
                    "value": conv.source_value,
                    "raw_expr": conv.raw_expr,
                    "media_form": norm_spec.media_form,
                    "source_unit": conv.source_unit,
                }
            )
        return claims, norm_spec.media_form, tuple(norm_spec.alloy_candidates)

    def open_sourcing_case(
        self,
        case_id: str,
        raw_inquiry: str,
        claims: list[dict[str, Any]] | None = None,
        media_form: str | None = None,
        alloy_scope: list[str] | tuple[str, ...] | None = None,
        absolute_pore_cap_um: float | int | str | None = None,
        created_at_utc: str | None = None,
    ) -> dict[str, Any]:
        """Open a sourcing inquiry; claims are auto-extracted when not supplied explicitly."""
        edition = self.dict_vault.get_active_edition()
        if claims is None or media_form is None or alloy_scope is None:
            auto_claims, auto_form, auto_alloys = self._extract_claims_from_inquiry(raw_inquiry)
            claims = claims if claims is not None else auto_claims
            media_form = media_form or auto_form
            alloy_scope = tuple(alloy_scope) if alloy_scope is not None else auto_alloys
        snapshot = self.sourcing_selection.open_case(
            case_id=case_id,
            raw_inquiry=raw_inquiry,
            claims=claims,
            config_hash=edition.config_hash,
            sku_rows=edition.payload.get("sku_index", []),
            media_form=media_form,
            alloy_scope=tuple(alloy_scope),
            absolute_pore_cap_um=absolute_pore_cap_um,
            created_at_utc=created_at_utc,
        )
        return snapshot.to_dict()

    def confirm_sourcing_case(
        self,
        case_id: str,
        confirmed_kind: str,
        confirmed_value: float,
        absolute_pore_cap_um: float | int | str | None = None,
        created_at_utc: str | None = None,
    ) -> dict[str, Any]:
        """Append a confirmed-precision revision; the original revision-0 disposition stays queryable."""
        edition = self.dict_vault.get_active_edition()
        snapshot = self.sourcing_selection.confirm_case(
            case_id=case_id,
            confirmed_kind=confirmed_kind,
            confirmed_value=confirmed_value,
            config_hash=edition.config_hash,
            sku_rows=edition.payload.get("sku_index", []),
            absolute_pore_cap_um=absolute_pore_cap_um,
            created_at_utc=created_at_utc,
        )
        return snapshot.to_dict()

    def get_sourcing_case(self, case_id: str, revision: int | None = None) -> dict[str, Any]:
        """Return one revision (default latest) of a sourcing inquiry with per-SKU reasons."""
        return self.sourcing_selection.get_snapshot(case_id, revision).to_dict()

    def list_sourcing_revisions(self, case_id: str) -> dict[str, Any]:
        """Return all immutable revisions so the original pre-confirmation disposition remains auditable."""
        snapshots = self.sourcing_selection.list_revisions(case_id)
        return {"case_id": case_id, "revisions": [s.to_dict() for s in snapshots]}

    def run_demo(self) -> dict[str, Any]:
        """Run deterministic end-to-end showcase over sample_data and edition transition."""
        dirty_path = self.root / "sample_data" / "dirty_filter_queries.json"
        dirty_cases = json.loads(dirty_path.read_text(encoding="utf-8"))
        query_outputs = [
            {
                "case_id": item["case_id"],
                "result": self.process_query(
                    item["raw_query"], eval_time_utc=item.get("eval_time_utc")
                ),
            }
            for item in dirty_cases
        ]

        editions_path = self.root / "sample_data" / "media_editions_dirty.json"
        editions_data = json.loads(editions_path.read_text(encoding="utf-8"))
        active = self.dict_vault.get_active_edition()
        patch_payload = json.loads(json.dumps(active.payload))
        patch_payload["alloy_synonyms"] = list(patch_payload.get("alloy_synonyms", [])) + list(
            editions_data["editions"][0]["alloy_synonyms_patch"]
        )
        pub_res = self.publish_edition(
            expected_version=active.version,
            edition_tag="demo-scc-condensed-v2",
            payload=patch_payload,
            author="demo-runner",
            canary_pct=25,
        )
        eval_summary = self.run_eval_probe()
        audit_chain = self.get_audit_chain()
        return {
            "mode": "demo",
            "query_count": len(query_outputs),
            "queries": query_outputs,
            "edition_publish": pub_res,
            "eval_summary": eval_summary,
            "audit_valid": audit_chain["verification"]["valid"],
            "audit_count": audit_chain["verification"]["total_records"],
        }

    def run_degraded_demo(self) -> dict[str, Any]:
        """Exercise unwritable-path fallback, extreme logits, overlapping windows, and stale lock."""
        with tempfile.TemporaryDirectory() as tmpdir:
            blocker = Path(tmpdir) / "blocker_file"
            blocker.write_text("not-a-directory", encoding="utf-8")
            degraded_coord = RewriteCoordinator(db_path=blocker / "nested.sqlite")

            editions_path = self.root / "sample_data" / "media_editions_dirty.json"
            editions_data = json.loads(editions_path.read_text(encoding="utf-8"))
            overlap_decision = degraded_coord.check_chloride(
                candidate_alloys=["SS316L", "Ti-GR2"],
                chloride_ppm=1500.0,
                temp_c=90.0,
                eval_time_utc="2026-07-01T00:00:00Z",
                override_rules=editions_data["overlapping_policy_rules"],
            )

            extreme_lse, extreme_probs = degraded_coord.logit_cal.stable_softmax(
                [500.0, 498.5, -500.0], temperature=1.45
            )
            stale_error_code = None
            try:
                degraded_coord.publish_edition(
                    expected_version=99,
                    edition_tag="stale-attempt",
                    payload=degraded_coord.dict_vault.get_active_edition().payload,
                )
            except ValueError as exc:
                stale_error_code = getattr(exc, "error_code", "STALE_VERSION_CONFLICT")

            ood_res = degraded_coord.process_query("quantum banana unicorn melody 999999")
            return {
                "mode": "degraded",
                "vault_status": degraded_coord.wal_vault.status.to_dict(),
                "overlap_conflicts_detected": len(overlap_decision["overlap_conflicts"]),
                "overlap_decision_allowed": overlap_decision["allowed"],
                "extreme_logits_finite": math.isfinite(extreme_lse) and all(math.isfinite(p) for p in extreme_probs),
                "stale_lock_rejected_code": stale_error_code,
                "ood_rejected": ood_res["calibration"]["is_ood_rejected"],
                "ood_reason": ood_res["calibration"]["rejection_reason"],
            }
