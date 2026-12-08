"""Inquiry-level sourcing selection with conflict-aware disposition and immutable revisions."""

from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Any, Sequence

from sinter_filter_query.pore_micron_norm.service import PoreMicronNormService
from sinter_filter_query.sinter_audit_log.service import SinterAuditLogService
from sinter_filter_query.sinter_wal_vault import SinterWalVault, utc_now_iso
from sinter_filter_query.sourcing_selection.contracts import (
    CASE_CONFIRMED,
    CASE_OPEN,
    HOLD_PENDING_CONFIRMATION,
    NOT_CANDIDATE,
    PURCHASE_READY,
    REASON_AGREED,
    REASON_ALLOY_SCOPE,
    REASON_BAND_BOTH,
    REASON_BAND_MESH_ONLY,
    REASON_BAND_MICRON_ONLY,
    REASON_CAP_HARD_VIOLATION,
    REASON_CONFIRMED_FIT,
    REASON_CONFIRMED_OOB,
    REASON_CONFLICT,
    REASON_OUT_OF_BAND,
    REASON_SINGLE_CLAIM,
    CaseAlreadyConfirmedError,
    CaseNotFoundError,
    SelectionSnapshot,
    SkuDisposition,
    SpecClaim,
    SpecInterpretation,
    STOCK_REFERENCE,
)

_QUANT = Decimal("0.000001")


def _d(value: float | int | str | Decimal) -> Decimal:
    """Build an exact Decimal from a JSON-origin numeric value without float coercion noise."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _q(value: Decimal) -> float:
    return float(value.quantize(_QUANT))


class SourcingSelectionService:
    """Turns mesh/micron inquiry claims into reason-backed, revisioned procurement dispositions."""

    def __init__(
        self,
        vault: SinterWalVault,
        micron_norm: PoreMicronNormService,
        audit_log: SinterAuditLogService | None = None,
        conflict_threshold: float = 1.15,
        match_band_pct: float = 0.30,
    ) -> None:
        self._vault = vault
        self._micron_norm = micron_norm
        self._audit_log = audit_log
        self.conflict_threshold = float(conflict_threshold)
        self.match_band_pct = float(match_band_pct)
        # Degraded-memory fallback stores.
        self._mem_cases: dict[str, dict[str, Any]] = {}
        self._mem_snapshots: dict[tuple[str, int], SelectionSnapshot] = {}
        self._ensure_schema()

    # ------------------------------------------------------------------ schema
    def _ensure_schema(self) -> None:
        if self._vault.is_degraded:
            return
        try:
            with self._vault.immediate_transaction() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS sourcing_cases (
                        case_id TEXT PRIMARY KEY,
                        latest_revision INTEGER NOT NULL,
                        case_status TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS sourcing_snapshots (
                        case_id TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        snapshot_json TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL,
                        PRIMARY KEY (case_id, revision)
                    );
                    """
                )
        except (OSError, sqlite3.Error):
            # Vault may flip to degraded after construction; memory fallback stays authoritative.
            pass

    # ------------------------------------------------------------- claim helpers
    def _coerce_claims(self, raw_claims: Sequence[dict[str, Any]], media_form: str) -> list[SpecClaim]:
        claims: list[SpecClaim] = []
        seen_ids: set[str] = set()
        for index, raw in enumerate(raw_claims):
            kind = str(raw.get("kind", "")).strip().lower()
            if kind not in {"micron", "mesh"}:
                raise ValueError(f"claim[{index}].kind must be 'micron' or 'mesh', got {kind!r}")
            value = raw.get("value")
            if not isinstance(value, (int, float)) or isinstance(value, bool) or float(value) <= 0.0:
                raise ValueError(f"claim[{index}].value must be a positive number")
            claim_id = str(raw.get("claim_id") or f"{kind}-{index + 1}")
            if claim_id in seen_ids:
                raise ValueError(f"duplicate claim_id {claim_id!r}")
            seen_ids.add(claim_id)
            claims.append(
                SpecClaim(
                    claim_id=claim_id,
                    kind=kind,
                    value=float(value),
                    raw_expr=str(raw.get("raw_expr") or f"{value}{'um' if kind == 'micron' else '目'}"),
                    media_form=str(raw.get("media_form") or media_form),
                    source_unit=str(raw.get("source_unit") or ("micron" if kind == "micron" else "mesh_cn")),
                )
            )
        # Deterministic order: same claim set in any input order yields the same evaluation.
        claims.sort(key=lambda c: (c.kind, _d(c.value), c.claim_id))
        return claims

    def _build_interpretations(self, claims: Sequence[SpecClaim]) -> list[SpecInterpretation]:
        interpretations: list[SpecInterpretation] = []
        for ordinal, claim in enumerate(claims, start=1):
            if claim.kind == "micron":
                absolute_um = claim.value
                nominal_um = round(
                    claim.value * (1.28 if claim.media_form == "sintered_powder" else 1.12), 2
                )
                interpolated = False
            else:
                conv = self._micron_norm.mesh_to_absolute_micron(claim.value, claim.media_form)
                absolute_um = float(conv["absolute_micron_um"])
                nominal_um = float(conv["nominal_micron_um"])
                interpolated = bool(conv["interpolated"])
            interpretations.append(
                SpecInterpretation(
                    interpretation_id=f"I{ordinal}",
                    source_claim_id=claim.claim_id,
                    source_kind=claim.kind,
                    source_value=claim.value,
                    absolute_micron_um=absolute_um,
                    nominal_micron_um=nominal_um,
                    interpolated=interpolated,
                )
            )
        return interpretations

    def _detect_conflict(
        self, interpretations: Sequence[SpecInterpretation]
    ) -> tuple[bool, float | None]:
        if len(interpretations) < 2:
            return False, None
        abs_values = [_d(i.absolute_micron_um) for i in interpretations]
        ratio = float((max(abs_values) / min(abs_values)).quantize(_QUANT))
        return ratio > self.conflict_threshold, ratio

    @staticmethod
    def _in_band(sku_um: Decimal, target_um: Decimal, band_pct: Decimal) -> bool:
        """Exact symmetric log-space band: target*(1-band) <= sku <= target*(1+band)."""
        lower = target_um * (Decimal("1") - band_pct)
        upper = target_um * (Decimal("1") + band_pct)
        return lower <= sku_um <= upper

    # ------------------------------------------------------------- disposition
    def _evaluate_pre_confirmation(
        self,
        sku_rows: Sequence[dict[str, Any]],
        interpretations: Sequence[SpecInterpretation],
        precision_conflict: bool,
        cap: Decimal | None,
        band_pct: Decimal,
        alloy_scope: frozenset[str],
    ) -> list[SkuDisposition]:
        target_by_id = {i.interpretation_id: _d(i.absolute_micron_um) for i in interpretations}
        dispositions: list[SkuDisposition] = []

        for row in sorted(sku_rows, key=lambda r: str(r["sku_id"])):
            sku_id = str(row["sku_id"])
            alloy = str(row["alloy"])
            sku_um = _d(row["micron_um"])
            media_form = str(row.get("form", ""))

            if alloy_scope and alloy not in alloy_scope:
                dispositions.append(
                    SkuDisposition(
                        sku_id=sku_id,
                        alloy=alloy,
                        micron_um=_q(sku_um),
                        media_form=media_form,
                        disposition=NOT_CANDIDATE,
                        reason_code=REASON_ALLOY_SCOPE,
                        reason=f"材质 {alloy} 不在询单限定材质范围内，不参与选型",
                        fits_interpretation_ids=(),
                        cap_violation=False,
                    )
                )
                continue

            # Hard absolute-pore cap: strict exact comparison, no rounding tolerance.
            if cap is not None and sku_um > cap:
                dispositions.append(
                    SkuDisposition(
                        sku_id=sku_id,
                        alloy=alloy,
                        micron_um=_q(sku_um),
                        media_form=media_form,
                        disposition=NOT_CANDIDATE,
                        reason_code=REASON_CAP_HARD_VIOLATION,
                        reason=(
                            f"绝对孔径 {_q(sku_um)}μm 超过询单绝对孔径上限 {_q(cap)}μm，"
                            "硬约束拦截，禁止采购（不因舍入误差放行）"
                        ),
                        fits_interpretation_ids=(),
                        cap_violation=True,
                    )
                )
                continue

            fit_ids = tuple(
                iid
                for iid, target in sorted(target_by_id.items())
                if self._in_band(sku_um, target, band_pct)
            )

            if not precision_conflict:
                if fit_ids:
                    dispositions.append(
                        SkuDisposition(
                            sku_id=sku_id,
                            alloy=alloy,
                            micron_um=_q(sku_um),
                            media_form=media_form,
                            disposition=STOCK_REFERENCE,
                            reason_code=REASON_BAND_BOTH,
                            reason=(
                                f"目数与微米表述一致（绝对精度 {_q(target_by_id[fit_ids[0]])}μm），"
                                f"SKU 孔径 {_q(sku_um)}μm 落在匹配带内，可供备货参考"
                            ),
                            fits_interpretation_ids=fit_ids,
                            cap_violation=False,
                        )
                    )
                else:
                    dispositions.append(
                        SkuDisposition(
                            sku_id=sku_id,
                            alloy=alloy,
                            micron_um=_q(sku_um),
                            media_form=media_form,
                            disposition=NOT_CANDIDATE,
                            reason_code=REASON_OUT_OF_BAND,
                            reason=(
                                f"SKU 孔径 {_q(sku_um)}μm 不在询单精度匹配带内，不建议备货"
                            ),
                            fits_interpretation_ids=(),
                            cap_violation=False,
                        )
                    )
                continue

            if len(fit_ids) == len(interpretations) and interpretations:
                disposition = STOCK_REFERENCE
                reason_code = REASON_BAND_BOTH
                reason = (
                    "目数与微米两种解释下均在匹配带内，精度冲突不影响该型号，"
                    "系统可先供备货参考（采购仍须等待询单确认后下单）"
                )
            elif len(fit_ids) == 1:
                disposition = HOLD_PENDING_CONFIRMATION
                matched_kind = next(
                    i.source_kind for i in interpretations if i.interpretation_id == fit_ids[0]
                )
                if matched_kind == "mesh":
                    reason_code = REASON_BAND_MESH_ONLY
                    reason = (
                        f"仅与目数换算解释（{fit_ids[0]}={_q(target_by_id[fit_ids[0]])}μm）匹配；"
                        "若客户真实意图为微米值则精度不符，须等确认后再采购"
                    )
                else:
                    reason_code = REASON_BAND_MICRON_ONLY
                    reason = (
                        f"仅与微米直述解释（{fit_ids[0]}={_q(target_by_id[fit_ids[0]])}μm）匹配；"
                        "若客户真实意图为目数换算则精度不符，须等确认后再采购"
                    )
            else:
                disposition = NOT_CANDIDATE
                reason_code = REASON_OUT_OF_BAND
                reason = "与目数、微米两种解释的匹配带均不重合，不建议备货"

            dispositions.append(
                SkuDisposition(
                    sku_id=sku_id,
                    alloy=alloy,
                    micron_um=_q(sku_um),
                    media_form=media_form,
                    disposition=disposition,
                    reason_code=reason_code,
                    reason=reason,
                    fits_interpretation_ids=fit_ids,
                    cap_violation=False,
                )
            )
        return dispositions

    def _evaluate_post_confirmation(
        self,
        sku_rows: Sequence[dict[str, Any]],
        confirmed_um: Decimal,
        cap: Decimal | None,
        band_pct: Decimal,
        alloy_scope: frozenset[str],
    ) -> list[SkuDisposition]:
        dispositions: list[SkuDisposition] = []
        for row in sorted(sku_rows, key=lambda r: str(r["sku_id"])):
            sku_id = str(row["sku_id"])
            alloy = str(row["alloy"])
            sku_um = _d(row["micron_um"])
            media_form = str(row.get("form", ""))

            if alloy_scope and alloy not in alloy_scope:
                dispositions.append(
                    SkuDisposition(
                        sku_id=sku_id,
                        alloy=alloy,
                        micron_um=_q(sku_um),
                        media_form=media_form,
                        disposition=NOT_CANDIDATE,
                        reason_code=REASON_ALLOY_SCOPE,
                        reason=f"材质 {alloy} 不在询单限定材质范围内，不参与选型",
                        fits_interpretation_ids=(),
                        cap_violation=False,
                    )
                )
                continue

            if cap is not None and sku_um > cap:
                dispositions.append(
                    SkuDisposition(
                        sku_id=sku_id,
                        alloy=alloy,
                        micron_um=_q(sku_um),
                        media_form=media_form,
                        disposition=NOT_CANDIDATE,
                        reason_code=REASON_CAP_HARD_VIOLATION,
                        reason=(
                            f"绝对孔径 {_q(sku_um)}μm 超过确认后的绝对孔径上限 {_q(cap)}μm，"
                            "硬约束拦截，禁止采购（不因舍入误差放行）"
                        ),
                        fits_interpretation_ids=(),
                        cap_violation=True,
                    )
                )
                continue

            if self._in_band(sku_um, confirmed_um, band_pct):
                dispositions.append(
                    SkuDisposition(
                        sku_id=sku_id,
                        alloy=alloy,
                        micron_um=_q(sku_um),
                        media_form=media_form,
                        disposition=PURCHASE_READY,
                        reason_code=REASON_CONFIRMED_FIT,
                        reason=(
                            f"客户已确认绝对精度 {_q(confirmed_um)}μm，SKU 孔径 {_q(sku_um)}μm "
                            "在匹配带内，可按确认值采购"
                        ),
                        fits_interpretation_ids=("CONFIRMED",),
                        cap_violation=False,
                    )
                )
            else:
                dispositions.append(
                    SkuDisposition(
                        sku_id=sku_id,
                        alloy=alloy,
                        micron_um=_q(sku_um),
                        media_form=media_form,
                        disposition=NOT_CANDIDATE,
                        reason_code=REASON_CONFIRMED_OOB,
                        reason=(
                            f"客户确认绝对精度 {_q(confirmed_um)}μm，SKU 孔径 {_q(sku_um)}μm "
                            "不在匹配带内，不予采购"
                        ),
                        fits_interpretation_ids=(),
                        cap_violation=False,
                    )
                )
        return dispositions

    @staticmethod
    def _summarize(dispositions: Sequence[SkuDisposition]) -> dict[str, list[str]]:
        summary = {
            STOCK_REFERENCE: [],
            HOLD_PENDING_CONFIRMATION: [],
            PURCHASE_READY: [],
            NOT_CANDIDATE: [],
            "REJECTED_ABSOLUTE_PORE_CAP": [],
        }
        for d in dispositions:
            summary[d.disposition].append(d.sku_id)
            if d.cap_violation:
                summary["REJECTED_ABSOLUTE_PORE_CAP"].append(d.sku_id)
        return summary

    def _reason_message(
        self,
        precision_conflict: bool,
        claim_count: int,
        conflict_ratio: float | None,
        cap: Decimal | None,
        confirmed: bool,
    ) -> tuple[tuple[str, ...], str]:
        cap_note = f"；绝对孔径上限 {_q(cap)}μm（超限硬拦截）" if cap is not None else ""
        if confirmed:
            return (
                ("PRECISION_CONFIRMED",) + ((REASON_CAP_HARD_VIOLATION,) if cap is not None else ()),
                "客户已补填确认精度，按确认值重算选型；历史修订快照仍保留原处置可查" + cap_note,
            )
        if precision_conflict:
            return (
                (REASON_CONFLICT,) + ((REASON_CAP_HARD_VIOLATION,) if cap is not None else ()),
                (
                    f"目数与微米换算结果对不上（最大/最小比 {conflict_ratio} 超过阈值 "
                    f"{self.conflict_threshold}），猜测精度可能买错滤芯：仅两种解释均匹配的型号"
                    f"可先供备货参考，其余挂起等客户确认{cap_note}"
                ),
            )
        if claim_count >= 2:
            return (
                (REASON_AGREED,) + ((REASON_CAP_HARD_VIOLATION,) if cap is not None else ()),
                f"目数与微米表述互相印证，按一致精度给出备货参考{cap_note}",
            )
        return (
            (REASON_SINGLE_CLAIM,) + ((REASON_CAP_HARD_VIOLATION,) if cap is not None else ()),
            f"询单仅含单一精度声明，按该精度给出备货参考{cap_note}",
        )

    # ------------------------------------------------------------- persistence
    def _persist_snapshot(self, snapshot: SelectionSnapshot) -> None:
        payload = json.dumps(snapshot.to_dict(), ensure_ascii=False, sort_keys=True)
        if self._vault.is_degraded:
            self._mem_snapshots[(snapshot.case_id, snapshot.revision)] = snapshot
            self._mem_cases[snapshot.case_id] = {
                "latest_revision": snapshot.revision,
                "case_status": snapshot.case_status,
                "created_at_utc": snapshot.created_at_utc,
                "updated_at_utc": snapshot.created_at_utc,
            }
            return
        try:
            with self._vault.immediate_transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO sourcing_snapshots(case_id, revision, snapshot_json, created_at_utc)
                    VALUES (?, ?, ?, ?);
                    """,
                    (snapshot.case_id, snapshot.revision, payload, snapshot.created_at_utc),
                )
                conn.execute(
                    """
                    INSERT INTO sourcing_cases(case_id, latest_revision, case_status, created_at_utc, updated_at_utc)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(case_id) DO UPDATE SET
                        latest_revision=excluded.latest_revision,
                        case_status=excluded.case_status,
                        updated_at_utc=excluded.updated_at_utc;
                    """,
                    (
                        snapshot.case_id,
                        snapshot.revision,
                        snapshot.case_status,
                        snapshot.created_at_utc,
                        snapshot.created_at_utc,
                    ),
                )
        except (OSError, sqlite3.Error):
            self._mem_snapshots[(snapshot.case_id, snapshot.revision)] = snapshot
            self._mem_cases[snapshot.case_id] = {
                "latest_revision": snapshot.revision,
                "case_status": snapshot.case_status,
                "created_at_utc": snapshot.created_at_utc,
                "updated_at_utc": snapshot.created_at_utc,
            }

    def _next_revision(self, case_id: str) -> int:
        existing = self._latest_case_row(case_id)
        return 0 if existing is None else int(existing["latest_revision"]) + 1

    def _latest_case_row(self, case_id: str) -> dict[str, Any] | None:
        if self._vault.is_degraded or case_id in self._mem_cases:
            return self._mem_cases.get(case_id)
        try:
            with self._vault.read_connection() as conn:
                row = conn.execute(
                    "SELECT case_id, latest_revision, case_status, created_at_utc, updated_at_utc "
                    "FROM sourcing_cases WHERE case_id = ?;",
                    (case_id,),
                ).fetchone()
        except (OSError, sqlite3.Error):
            return self._mem_cases.get(case_id)
        if row is None:
            return None
        return {
            "case_id": str(row["case_id"]),
            "latest_revision": int(row["latest_revision"]),
            "case_status": str(row["case_status"]),
            "created_at_utc": str(row["created_at_utc"]),
            "updated_at_utc": str(row["updated_at_utc"]),
        }

    def _load_snapshot(self, case_id: str, revision: int) -> SelectionSnapshot | None:
        key = (case_id, revision)
        if key in self._mem_snapshots:
            return self._mem_snapshots[key]
        if self._vault.is_degraded:
            return None
        try:
            with self._vault.read_connection() as conn:
                row = conn.execute(
                    "SELECT snapshot_json FROM sourcing_snapshots WHERE case_id = ? AND revision = ?;",
                    (case_id, revision),
                ).fetchone()
        except (OSError, sqlite3.Error):
            return self._mem_snapshots.get(key)
        if row is None:
            return None
        return self._snapshot_from_dict(json.loads(str(row["snapshot_json"])))

    @staticmethod
    def _snapshot_from_dict(data: dict[str, Any]) -> SelectionSnapshot:
        return SelectionSnapshot(
            case_id=str(data["case_id"]),
            revision=int(data["revision"]),
            case_status=str(data["case_status"]),
            created_at_utc=str(data["created_at_utc"]),
            config_hash=str(data["config_hash"]),
            raw_inquiry=str(data["raw_inquiry"]),
            media_form=str(data["media_form"]),
            alloy_scope=tuple(data.get("alloy_scope", [])),
            claims=tuple(
                SpecClaim(
                    claim_id=str(c["claim_id"]),
                    kind=str(c["kind"]),
                    value=float(c["value"]),
                    raw_expr=str(c["raw_expr"]),
                    media_form=str(c["media_form"]),
                    source_unit=str(c["source_unit"]),
                )
                for c in data.get("claims", [])
            ),
            interpretations=tuple(
                SpecInterpretation(
                    interpretation_id=str(i["interpretation_id"]),
                    source_claim_id=str(i["source_claim_id"]),
                    source_kind=str(i["source_kind"]),
                    source_value=float(i["source_value"]),
                    absolute_micron_um=float(i["absolute_micron_um"]),
                    nominal_micron_um=float(i["nominal_micron_um"]),
                    interpolated=bool(i["interpolated"]),
                )
                for i in data.get("interpretations", [])
            ),
            precision_conflict=bool(data["precision_conflict"]),
            conflict_ratio=data.get("conflict_ratio"),
            conflict_threshold=float(data["conflict_threshold"]),
            absolute_pore_cap_um=data.get("absolute_pore_cap_um"),
            match_band_pct=float(data["match_band_pct"]),
            dispositions=tuple(
                SkuDisposition(
                    sku_id=str(d["sku_id"]),
                    alloy=str(d["alloy"]),
                    micron_um=float(d["micron_um"]),
                    media_form=str(d["media_form"]),
                    disposition=str(d["disposition"]),
                    reason_code=str(d["reason_code"]),
                    reason=str(d["reason"]),
                    fits_interpretation_ids=tuple(d.get("fits_interpretation_ids", [])),
                    cap_violation=bool(d["cap_violation"]),
                )
                for d in data.get("dispositions", [])
            ),
            procurement_summary={k: list(v) for k, v in data.get("procurement_summary", {}).items()},
            confirmed_absolute_micron_um=data.get("confirmed_absolute_micron_um"),
            confirmed_source=data.get("confirmed_source"),
            reason_codes=tuple(data.get("reason_codes", [])),
            reason_message=str(data["reason_message"]),
            audit_event_id=data.get("audit_event_id"),
        )

    def _append_audit(
        self,
        event_type: str,
        config_hash: str,
        payload: dict[str, Any],
        created_at_utc: str,
    ) -> str | None:
        if self._audit_log is None:
            return None
        record = self._audit_log.append_event(
            event_type=event_type,
            config_hash=config_hash,
            payload=payload,
            event_id=f"evt-{uuid.uuid4().hex[:16]}",
            created_at_utc=created_at_utc,
        )
        return record.event_id

    # ------------------------------------------------------------- public API
    def open_case(
        self,
        case_id: str,
        raw_inquiry: str,
        claims: Sequence[dict[str, Any]],
        config_hash: str,
        sku_rows: Sequence[dict[str, Any]],
        media_form: str = "sintered_powder",
        alloy_scope: Sequence[str] = (),
        absolute_pore_cap_um: float | int | str | Decimal | None = None,
        created_at_utc: str | None = None,
    ) -> SelectionSnapshot:
        """Open an inquiry case and compute the revision-0 sourcing disposition."""
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("case_id must be a non-empty string")
        if self._latest_case_row(case_id) is not None:
            raise ValueError(f"case_id {case_id!r} already exists; use confirm_case to add a revision")
        if not claims:
            raise ValueError("at least one precision claim is required")

        ts = created_at_utc or utc_now_iso()
        coerced_claims = self._coerce_claims(claims, media_form)
        interpretations = self._build_interpretations(coerced_claims)
        precision_conflict, conflict_ratio = self._detect_conflict(interpretations)

        cap = _d(absolute_pore_cap_um) if absolute_pore_cap_um is not None else None
        band_pct = _d(self.match_band_pct)
        alloy_frozen = frozenset(alloy_scope)

        dispositions = self._evaluate_pre_confirmation(
            sku_rows=sku_rows,
            interpretations=interpretations,
            precision_conflict=precision_conflict,
            cap=cap,
            band_pct=band_pct,
            alloy_scope=alloy_frozen,
        )
        reason_codes, reason_message = self._reason_message(
            precision_conflict=precision_conflict,
            claim_count=len(coerced_claims),
            conflict_ratio=conflict_ratio,
            cap=cap,
            confirmed=False,
        )
        snapshot = SelectionSnapshot(
            case_id=case_id,
            revision=0,
            case_status=CASE_OPEN,
            created_at_utc=ts,
            config_hash=config_hash,
            raw_inquiry=raw_inquiry,
            media_form=media_form,
            alloy_scope=tuple(sorted(alloy_frozen)),
            claims=tuple(coerced_claims),
            interpretations=tuple(interpretations),
            precision_conflict=precision_conflict,
            conflict_ratio=conflict_ratio,
            conflict_threshold=self.conflict_threshold,
            absolute_pore_cap_um=_q(cap) if cap is not None else None,
            match_band_pct=self.match_band_pct,
            dispositions=tuple(dispositions),
            procurement_summary=self._summarize(dispositions),
            confirmed_absolute_micron_um=None,
            confirmed_source=None,
            reason_codes=reason_codes,
            reason_message=reason_message,
        )
        audit_id = self._append_audit(
            "SOURCING_CASE_OPENED",
            config_hash,
            {
                "case_id": case_id,
                "revision": 0,
                "raw_inquiry": raw_inquiry,
                "precision_conflict": precision_conflict,
                "conflict_ratio": conflict_ratio,
                "absolute_pore_cap_um": snapshot.absolute_pore_cap_um,
                "stock_reference_skus": snapshot.procurement_summary[STOCK_REFERENCE],
                "hold_skus": snapshot.procurement_summary[HOLD_PENDING_CONFIRMATION],
                "cap_rejected_skus": snapshot.procurement_summary["REJECTED_ABSOLUTE_PORE_CAP"],
                "reason_codes": list(reason_codes),
            },
            ts,
        )
        snapshot = SelectionSnapshot(**{**snapshot.__dict__, "audit_event_id": audit_id})
        self._persist_snapshot(snapshot)
        return snapshot

    def confirm_case(
        self,
        case_id: str,
        confirmed_kind: str,
        confirmed_value: float | int,
        config_hash: str,
        sku_rows: Sequence[dict[str, Any]],
        media_form: str | None = None,
        alloy_scope: Sequence[str] | None = None,
        absolute_pore_cap_um: float | int | str | Decimal | None = None,
        created_at_utc: str | None = None,
    ) -> SelectionSnapshot:
        """Apply the customer-confirmed precision and append a new immutable selection revision."""
        prior_row = self._latest_case_row(case_id)
        if prior_row is None:
            raise CaseNotFoundError(case_id)
        if prior_row["case_status"] == CASE_CONFIRMED:
            raise CaseAlreadyConfirmedError(f"case {case_id!r} is already confirmed")
        prior = self._load_snapshot(case_id, int(prior_row["latest_revision"]))
        if prior is None:
            raise CaseNotFoundError(case_id)

        kind = str(confirmed_kind).strip().lower()
        if kind not in {"micron", "mesh"}:
            raise ValueError("confirmed_kind must be 'micron' or 'mesh'")
        if not isinstance(confirmed_value, (int, float)) or isinstance(confirmed_value, bool):
            raise ValueError("confirmed_value must be a number")
        if float(confirmed_value) <= 0.0:
            raise ValueError("confirmed_value must be positive")

        ts = created_at_utc or utc_now_iso()
        form = media_form or prior.media_form
        if kind == "micron":
            confirmed_um = _d(confirmed_value)
            confirmed_source = f"micron:{confirmed_value}"
        else:
            conv = self._micron_norm.mesh_to_absolute_micron(float(confirmed_value), form)
            confirmed_um = _d(conv["absolute_micron_um"])
            confirmed_source = f"mesh:{confirmed_value}"

        if alloy_scope is None:
            alloy_frozen = frozenset(prior.alloy_scope)
        else:
            alloy_frozen = frozenset(alloy_scope)
        if absolute_pore_cap_um is None:
            cap = _d(prior.absolute_pore_cap_um) if prior.absolute_pore_cap_um is not None else None
        else:
            cap = _d(absolute_pore_cap_um)
        band_pct = _d(self.match_band_pct)

        dispositions = self._evaluate_post_confirmation(
            sku_rows=sku_rows,
            confirmed_um=confirmed_um,
            cap=cap,
            band_pct=band_pct,
            alloy_scope=alloy_frozen,
        )
        reason_codes, reason_message = self._reason_message(
            precision_conflict=False,
            claim_count=len(prior.claims),
            conflict_ratio=None,
            cap=cap,
            confirmed=True,
        )
        revision = int(prior_row["latest_revision"]) + 1
        snapshot = SelectionSnapshot(
            case_id=case_id,
            revision=revision,
            case_status=CASE_CONFIRMED,
            created_at_utc=ts,
            config_hash=config_hash,
            raw_inquiry=prior.raw_inquiry,
            media_form=form,
            alloy_scope=tuple(sorted(alloy_frozen)),
            claims=prior.claims,
            interpretations=prior.interpretations,
            precision_conflict=prior.precision_conflict,
            conflict_ratio=prior.conflict_ratio,
            conflict_threshold=prior.conflict_threshold,
            absolute_pore_cap_um=_q(cap) if cap is not None else None,
            match_band_pct=self.match_band_pct,
            dispositions=tuple(dispositions),
            procurement_summary=self._summarize(dispositions),
            confirmed_absolute_micron_um=_q(confirmed_um),
            confirmed_source=confirmed_source,
            reason_codes=reason_codes,
            reason_message=reason_message,
        )
        audit_id = self._append_audit(
            "SOURCING_CASE_CONFIRMED",
            config_hash,
            {
                "case_id": case_id,
                "revision": revision,
                "previous_revision": revision - 1,
                "confirmed_source": confirmed_source,
                "confirmed_absolute_micron_um": _q(confirmed_um),
                "absolute_pore_cap_um": snapshot.absolute_pore_cap_um,
                "purchase_ready_skus": snapshot.procurement_summary[PURCHASE_READY],
                "cap_rejected_skus": snapshot.procurement_summary["REJECTED_ABSOLUTE_PORE_CAP"],
                "reason_codes": list(reason_codes),
            },
            ts,
        )
        snapshot = SelectionSnapshot(**{**snapshot.__dict__, "audit_event_id": audit_id})
        self._persist_snapshot(snapshot)
        return snapshot

    def get_snapshot(self, case_id: str, revision: int | None = None) -> SelectionSnapshot:
        """Return one revision (default: latest) of an inquiry case without mutating anything."""
        row = self._latest_case_row(case_id)
        if row is None:
            raise CaseNotFoundError(case_id)
        wanted = int(row["latest_revision"]) if revision is None else revision
        snapshot = self._load_snapshot(case_id, wanted)
        if snapshot is None:
            raise CaseNotFoundError(f"{case_id} revision {wanted}")
        return snapshot

    def list_revisions(self, case_id: str) -> list[SelectionSnapshot]:
        """Return every immutable revision of a case, oldest first; revision 0 keeps the original disposition."""
        row = self._latest_case_row(case_id)
        if row is None:
            raise CaseNotFoundError(case_id)
        return [
            snapshot
            for rev in range(int(row["latest_revision"]) + 1)
            if (snapshot := self._load_snapshot(case_id, rev)) is not None
        ]
