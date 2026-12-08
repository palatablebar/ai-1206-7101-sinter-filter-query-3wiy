"""Data contracts for pore_micron_norm."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AlloyGradeSpec:
    """Corrosion resistance envelope and physical metadata for a sintered alloy grade."""

    canonical_code: str
    family: str
    corrosion_class: int
    max_chloride_ppm: float
    max_temp_c: float
    min_ph: float
    density_g_cm3: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_code": self.canonical_code,
            "family": self.family,
            "corrosion_class": self.corrosion_class,
            "max_chloride_ppm": self.max_chloride_ppm,
            "max_temp_c": self.max_temp_c,
            "min_ph": self.min_ph,
            "density_g_cm3": self.density_g_cm3,
        }


@dataclass(frozen=True)
class MicronConversion:
    """Converted sintered filtration pore rating, porosity, bubble point, and DP grade."""

    raw_expr: str
    source_unit: str
    source_value: float
    absolute_micron_um: float
    nominal_micron_um: float
    mesh_equivalent: int | None
    porosity_pct: float
    bubble_point_kpa: float
    pressure_drop_grade: str
    estimated_dp_kpa_at_1m3h: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_expr": self.raw_expr,
            "source_unit": self.source_unit,
            "source_value": self.source_value,
            "absolute_micron_um": self.absolute_micron_um,
            "nominal_micron_um": self.nominal_micron_um,
            "mesh_equivalent": self.mesh_equivalent,
            "porosity_pct": self.porosity_pct,
            "bubble_point_kpa": self.bubble_point_kpa,
            "pressure_drop_grade": self.pressure_drop_grade,
            "estimated_dp_kpa_at_1m3h": self.estimated_dp_kpa_at_1m3h,
        }


@dataclass(frozen=True)
class NormalizedFilterSpec:
    """Structured engineering specification extracted from a filter query."""

    cleaned_query: str
    micron_specs: tuple[MicronConversion, ...]
    primary_micron_um: float | None
    alloy_candidates: tuple[str, ...]
    media_form: str
    operating_chloride_ppm: float | None
    operating_temp_c: float | None
    operating_ph: float | None
    diagnostics: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cleaned_query": self.cleaned_query,
            "micron_specs": [m.to_dict() for m in self.micron_specs],
            "primary_micron_um": self.primary_micron_um,
            "alloy_candidates": list(self.alloy_candidates),
            "media_form": self.media_form,
            "operating_chloride_ppm": self.operating_chloride_ppm,
            "operating_temp_c": self.operating_temp_c,
            "operating_ph": self.operating_ph,
            "diagnostics": list(self.diagnostics),
        }
