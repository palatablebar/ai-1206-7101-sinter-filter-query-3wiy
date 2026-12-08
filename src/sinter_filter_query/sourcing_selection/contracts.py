"""Data contracts for sourcing_selection (inquiry-driven procurement disposition)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Disposition buckets assigned to each SKU against an inquiry.
# Pre-confirmation (revision 0) buckets:
STOCK_REFERENCE = "STOCK_REFERENCE"
HOLD_PENDING_CONFIRMATION = "HOLD_PENDING_CONFIRMATION"
NOT_CANDIDATE = "NOT_CANDIDATE"
# Post-confirmation buckets (revision >= 1):
PURCHASE_READY = "PURCHASE_READY"

# Case-level status
CASE_OPEN = "OPEN_PENDING_CONFIRMATION"
CASE_CONFIRMED = "CONFIRMED"

# Reason codes
REASON_CONFLICT = "MESH_MICRON_MISMATCH"
REASON_AGREED = "MESH_MICRON_AGREED"
REASON_SINGLE_CLAIM = "SINGLE_SPEC_CLAIM"
REASON_CAP_HARD_VIOLATION = "REJECTED_ABSOLUTE_PORE_CAP"
REASON_BAND_BOTH = "FITS_BOTH_INTERPRETATIONS"
REASON_BAND_MESH_ONLY = "FITS_MESH_INTERPRETATION_ONLY"
REASON_BAND_MICRON_ONLY = "FITS_MICRON_INTERPRETATION_ONLY"
REASON_OUT_OF_BAND = "OUTSIDE_MATCH_BAND"
REASON_CONFIRMED_FIT = "CONFIRMED_PRECISION_MATCH"
REASON_CONFIRMED_OOB = "CONFIRMED_PRECISION_MISMATCH"
REASON_ALLOY_SCOPE = "ALLOY_OUT_OF_INQUIRY_SCOPE"


class CaseNotFoundError(KeyError):
    """Raised when an inquiry case id does not exist."""


class CaseAlreadyConfirmedError(ValueError):
    """Raised when a confirmation is attempted on an already confirmed inquiry case."""


@dataclass(frozen=True)
class SpecClaim:
    """One raw precision claim on an inquiry: either an absolute micron value or a mesh value."""

    claim_id: str
    kind: str  # "micron" | "mesh"
    value: float
    raw_expr: str
    media_form: str
    source_unit: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "kind": self.kind,
            "value": self.value,
            "raw_expr": self.raw_expr,
            "media_form": self.media_form,
            "source_unit": self.source_unit,
        }


@dataclass(frozen=True)
class SpecInterpretation:
    """An absolute-micron interpretation derived from one claim via the shared conversion table."""

    interpretation_id: str
    source_claim_id: str
    source_kind: str
    source_value: float
    absolute_micron_um: float
    nominal_micron_um: float
    interpolated: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "interpretation_id": self.interpretation_id,
            "source_claim_id": self.source_claim_id,
            "source_kind": self.source_kind,
            "source_value": self.source_value,
            "absolute_micron_um": self.absolute_micron_um,
            "nominal_micron_um": self.nominal_micron_um,
            "interpolated": self.interpolated,
        }


@dataclass(frozen=True)
class SkuDisposition:
    """Per-SKU procurement disposition with an explicit, human-reviewable reason."""

    sku_id: str
    alloy: str
    micron_um: float
    media_form: str
    disposition: str
    reason_code: str
    reason: str
    fits_interpretation_ids: tuple[str, ...]
    cap_violation: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "alloy": self.alloy,
            "micron_um": self.micron_um,
            "media_form": self.media_form,
            "disposition": self.disposition,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "fits_interpretation_ids": list(self.fits_interpretation_ids),
            "cap_violation": self.cap_violation,
        }


@dataclass(frozen=True)
class SelectionSnapshot:
    """Immutable point-in-time selection result for one revision of an inquiry case."""

    case_id: str
    revision: int
    case_status: str
    created_at_utc: str
    config_hash: str
    raw_inquiry: str
    media_form: str
    alloy_scope: tuple[str, ...]
    claims: tuple[SpecClaim, ...]
    interpretations: tuple[SpecInterpretation, ...]
    precision_conflict: bool
    conflict_ratio: float | None
    conflict_threshold: float
    absolute_pore_cap_um: float | None
    match_band_pct: float
    dispositions: tuple[SkuDisposition, ...]
    procurement_summary: dict[str, list[str]]
    confirmed_absolute_micron_um: float | None
    confirmed_source: str | None
    reason_codes: tuple[str, ...]
    reason_message: str
    audit_event_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "revision": self.revision,
            "case_status": self.case_status,
            "created_at_utc": self.created_at_utc,
            "config_hash": self.config_hash,
            "raw_inquiry": self.raw_inquiry,
            "media_form": self.media_form,
            "alloy_scope": list(self.alloy_scope),
            "claims": [c.to_dict() for c in self.claims],
            "interpretations": [i.to_dict() for i in self.interpretations],
            "precision_conflict": self.precision_conflict,
            "conflict_ratio": self.conflict_ratio,
            "conflict_threshold": self.conflict_threshold,
            "absolute_pore_cap_um": self.absolute_pore_cap_um,
            "match_band_pct": self.match_band_pct,
            "dispositions": [d.to_dict() for d in self.dispositions],
            "procurement_summary": {k: list(v) for k, v in self.procurement_summary.items()},
            "confirmed_absolute_micron_um": self.confirmed_absolute_micron_um,
            "confirmed_source": self.confirmed_source,
            "reason_codes": list(self.reason_codes),
            "reason_message": self.reason_message,
            "audit_event_id": self.audit_event_id,
        }
