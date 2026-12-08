"""Sintered filter micron/mesh normalization, porosity, bubble-point, and alloy parser."""

from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any

from sinter_filter_query.pore_micron_norm.contracts import (
    AlloyGradeSpec,
    MicronConversion,
    NormalizedFilterSpec,
)

DEFAULT_MESH_TABLE: tuple[dict[str, Any], ...] = (
    {"mesh": 50, "nominal_um": 297.0, "abs_powder_um": 220.0, "abs_mesh_um": 280.0},
    {"mesh": 80, "nominal_um": 177.0, "abs_powder_um": 135.0, "abs_mesh_um": 165.0},
    {"mesh": 100, "nominal_um": 149.0, "abs_powder_um": 110.0, "abs_mesh_um": 140.0},
    {"mesh": 150, "nominal_um": 105.0, "abs_powder_um": 75.0, "abs_mesh_um": 95.0},
    {"mesh": 200, "nominal_um": 74.0, "abs_powder_um": 50.0, "abs_mesh_um": 65.0},
    {"mesh": 250, "nominal_um": 63.0, "abs_powder_um": 40.0, "abs_mesh_um": 55.0},
    {"mesh": 300, "nominal_um": 48.0, "abs_powder_um": 30.0, "abs_mesh_um": 42.0},
    {"mesh": 325, "nominal_um": 44.0, "abs_powder_um": 25.0, "abs_mesh_um": 38.0},
    {"mesh": 400, "nominal_um": 37.0, "abs_powder_um": 20.0, "abs_mesh_um": 32.0},
    {"mesh": 500, "nominal_um": 25.0, "abs_powder_um": 15.0, "abs_mesh_um": 22.0},
    {"mesh": 635, "nominal_um": 20.0, "abs_powder_um": 10.0, "abs_mesh_um": 16.0},
    {"mesh": 800, "nominal_um": 15.0, "abs_powder_um": 8.0, "abs_mesh_um": 12.0},
    {"mesh": 1000, "nominal_um": 10.0, "abs_powder_um": 5.0, "abs_mesh_um": 8.0},
    {"mesh": 1500, "nominal_um": 5.0, "abs_powder_um": 3.0, "abs_mesh_um": 4.5},
    {"mesh": 2000, "nominal_um": 3.0, "abs_powder_um": 1.5, "abs_mesh_um": 2.5},
    {"mesh": 3000, "nominal_um": 1.0, "abs_powder_um": 0.5, "abs_mesh_um": 0.9},
)

ALLOY_SPECS: dict[str, AlloyGradeSpec] = {
    "SS304": AlloyGradeSpec("SS304", "austenitic_stainless", 1, 50.0, 300.0, 5.0, 7.93),
    "SS316L": AlloyGradeSpec("SS316L", "austenitic_molybdenum", 2, 180.0, 380.0, 3.5, 7.98),
    "Monel-400": AlloyGradeSpec("Monel-400", "nickel_copper", 3, 40000.0, 320.0, 1.5, 8.80),
    "Ti-GR2": AlloyGradeSpec("Ti-GR2", "commercially_pure_titanium", 4, 25000.0, 260.0, 1.0, 4.51),
    "Hastelloy-C276": AlloyGradeSpec("Hastelloy-C276", "nickel_moly_chromium", 5, 80000.0, 420.0, 0.0, 8.89),
}

_ALLOY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:hastelloy[-\s]?c276|哈氏c276|哈氏合金|hc276|c-?276)", re.I), "Hastelloy-C276"),
    (re.compile(r"(?:monel[-\s]?400|蒙乃尔|m400)", re.I), "Monel-400"),
    (re.compile(r"(?:ti[-\s]?gr2|纯钛烧结|钛粉滤芯|烧结钛|钛棒|ta[12])", re.I), "Ti-GR2"),
    (re.compile(r"(?:ss\s?316l|不锈钢316l|316不锈钢|316l)", re.I), "SS316L"),
    (re.compile(r"(?:ss\s?304l?|不锈钢304|304l?)", re.I), "SS304"),
)

_MICRON_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(μm|um|微米|micron)", re.I)
_MESH_RE = re.compile(r"#?(-?\d+(?:\.\d+)?)\s*(目|mesh)", re.I)
_CL_PPM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:ppm|mg/l)(?=\s*(?:cl|氯|$|\b))", re.I)
_CL_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:cl|nacl|氯|盐水|盐酸|hcl)", re.I)
_TEMP_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:°c|℃|摄氏度)", re.I)
_PH_RE = re.compile(r"ph\s*[:=]?\s*(\d+(?:\.\d+)?)", re.I)


class PoreMicronNormService:
    """Converts sintered mesh/micron expressions to absolute micron rating, DP grade, and porosity."""

    def __init__(self, mesh_table: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = None) -> None:
        raw_table = mesh_table or DEFAULT_MESH_TABLE
        self._table = sorted((dict(row) for row in raw_table), key=lambda r: float(r["mesh"]))

    @staticmethod
    def infer_media_form(cleaned_query: str) -> str:
        if "折波" in cleaned_query or "pleated" in cleaned_query.lower():
            return "pleated_mesh"
        if "纤维毡" in cleaned_query or "felt" in cleaned_query.lower():
            return "sintered_fiber_felt"
        if "烧结网" in cleaned_query or "mesh" in cleaned_query.lower():
            return "sintered_mesh"
        if "钛棒" in cleaned_query or "粉" in cleaned_query or "powder" in cleaned_query.lower():
            return "sintered_powder"
        return "sintered_powder"

    @staticmethod
    def compute_porosity_and_dp(abs_micron: float, media_form: str) -> tuple[float, float, str, float]:
        """Estimate porosity (%), IPA bubble point (kPa), DP grade, and delta-P at 1 m3/h."""
        clamped_um = max(abs_micron, 0.2)
        bubble_point_kpa = round(86.8 / clamped_um, 2)

        base_porosity = {
            "sintered_powder": 34.0,
            "sintered_mesh": 44.0,
            "pleated_mesh": 50.0,
            "sintered_fiber_felt": 72.0,
        }.get(media_form, 38.0)
        porosity_pct = round(min(84.0, max(24.0, base_porosity + 2.1 * math.log10(clamped_um + 1.0))), 2)

        area_factor = 3.2 if media_form == "pleated_mesh" else 1.0
        dp_kpa = round((145.0 / (clamped_um ** 0.72)) / area_factor, 2)

        if dp_kpa < 15.0:
            dp_grade = "DP-LOW"
        elif dp_kpa < 45.0:
            dp_grade = "DP-MED"
        elif dp_kpa < 110.0:
            dp_grade = "DP-HIGH"
        else:
            dp_grade = "DP-ULTRA"
        return porosity_pct, bubble_point_kpa, dp_grade, dp_kpa

    def _interpolate_mesh(self, mesh_val: float, media_form: str) -> tuple[float, float, bool]:
        """Log-linearly interpolate nominal and absolute micron rating from mesh table."""
        exact = next((r for r in self._table if abs(float(r["mesh"]) - mesh_val) < 1e-6), None)
        is_powder = media_form == "sintered_powder"
        if exact is not None:
            abs_um = float(exact["abs_powder_um"] if is_powder else exact["abs_mesh_um"])
            return float(exact["nominal_um"]), abs_um, False

        if mesh_val <= float(self._table[0]["mesh"]):
            nom = 14830.0 / (mesh_val ** 0.985)
            abs_um = nom * (0.74 if is_powder else 0.92)
            return round(nom, 2), round(abs_um, 2), True

        if mesh_val >= float(self._table[-1]["mesh"]):
            nom = max(0.3, 14830.0 / (mesh_val ** 1.12))
            abs_um = nom * (0.55 if is_powder else 0.85)
            return round(nom, 2), round(abs_um, 2), True

        for i in range(len(self._table) - 1):
            lo, hi = self._table[i], self._table[i + 1]
            m0, m1 = float(lo["mesh"]), float(hi["mesh"])
            if m0 <= mesh_val <= m1:
                t = (math.log(mesh_val) - math.log(m0)) / (math.log(m1) - math.log(m0))
                nom0, nom1 = float(lo["nominal_um"]), float(hi["nominal_um"])
                abs0 = float(lo["abs_powder_um"] if is_powder else lo["abs_mesh_um"])
                abs1 = float(hi["abs_powder_um"] if is_powder else hi["abs_mesh_um"])
                nom = math.exp(math.log(nom0) + t * (math.log(nom1) - math.log(nom0)))
                abs_um = math.exp(math.log(abs0) + t * (math.log(abs1) - math.log(abs0)))
                return round(nom, 2), round(abs_um, 2), True
        return 25.0, 20.0, True

    def _estimate_mesh_from_micron(self, nominal_um: float) -> int:
        closest = min(self._table, key=lambda r: abs(float(r["nominal_um"]) - nominal_um))
        return int(closest["mesh"])

    def mesh_to_absolute_micron(self, mesh_value: float, media_form: str | None = None) -> dict[str, Any]:
        """Public single-source mesh -> micron conversion (exact table hit or log-linear interpolation).

        Returns nominal/absolute micron ratings for the media form so sourcing decisions reuse
        the same SPEC 1.2 table and interpolation as the normalization pipeline.
        """
        form = media_form or "sintered_powder"
        if mesh_value <= 0.0:
            raise ValueError("mesh_value must be positive")
        nominal_um, absolute_um, interpolated = self._interpolate_mesh(float(mesh_value), form)
        return {
            "mesh": float(mesh_value),
            "media_form": form,
            "nominal_micron_um": float(nominal_um),
            "absolute_micron_um": float(absolute_um),
            "interpolated": bool(interpolated),
        }

    def normalize(self, cleaned_query: str) -> NormalizedFilterSpec:
        """Parse micron/mesh expressions, alloys, media form, and chemical process conditions."""
        diagnostics: list[str] = []
        media_form = self.infer_media_form(cleaned_query)
        conversions: list[MicronConversion] = []

        for m in _MICRON_RE.finditer(cleaned_query):
            val = float(m.group(1))
            if val <= 0.0:
                diagnostics.append("ERR_ZERO_OR_NEGATIVE_MICRON")
                continue
            unit_raw = m.group(2).lower()
            source_unit = "micron" if unit_raw in {"μm", "um", "micron"} else "micron_cn"
            abs_um = round(val, 2)
            nom_um = round(val * (1.28 if media_form == "sintered_powder" else 1.12), 2)
            porosity, bp_kpa, dp_grade, dp_kpa = self.compute_porosity_and_dp(abs_um, media_form)
            conversions.append(
                MicronConversion(
                    raw_expr=m.group(0),
                    source_unit=source_unit,
                    source_value=val,
                    absolute_micron_um=abs_um,
                    nominal_micron_um=nom_um,
                    mesh_equivalent=self._estimate_mesh_from_micron(nom_um),
                    porosity_pct=porosity,
                    bubble_point_kpa=bp_kpa,
                    pressure_drop_grade=dp_grade,
                    estimated_dp_kpa_at_1m3h=dp_kpa,
                )
            )

        for m in _MESH_RE.finditer(cleaned_query):
            val = float(m.group(1))
            if val <= 0.0:
                diagnostics.append("ERR_ZERO_OR_NEGATIVE_MESH")
                continue
            if val < 10.0 or val > 5000.0:
                diagnostics.append("WARN_OUT_OF_RANGE_MESH")
            nom_um, abs_um, interpolated = self._interpolate_mesh(val, media_form)
            if interpolated:
                diagnostics.append("INFO_INTERPOLATED_MESH")
            unit_raw = m.group(2).lower()
            source_unit = "mesh_cn" if unit_raw == "目" else "mesh_us"
            porosity, bp_kpa, dp_grade, dp_kpa = self.compute_porosity_and_dp(abs_um, media_form)
            conversions.append(
                MicronConversion(
                    raw_expr=m.group(0),
                    source_unit=source_unit,
                    source_value=val,
                    absolute_micron_um=abs_um,
                    nominal_micron_um=nom_um,
                    mesh_equivalent=int(round(val)),
                    porosity_pct=porosity,
                    bubble_point_kpa=bp_kpa,
                    pressure_drop_grade=dp_grade,
                    estimated_dp_kpa_at_1m3h=dp_kpa,
                )
            )

        if len(conversions) > 1:
            vals = [c.absolute_micron_um for c in conversions]
            if max(vals) > min(vals) * 1.6:
                diagnostics.append("WARN_CONFLICTING_MICRON_SPECS")

        alloys: list[str] = []
        for pattern, canonical in _ALLOY_PATTERNS:
            if pattern.search(cleaned_query) and canonical not in alloys:
                alloys.append(canonical)

        chloride_ppm: float | None = None
        cl_m = _CL_PPM_RE.search(cleaned_query)
        if cl_m:
            chloride_ppm = float(cl_m.group(1))
        else:
            pct_m = _CL_PCT_RE.search(cleaned_query)
            if pct_m:
                chloride_ppm = float(pct_m.group(1)) * 10000.0
            elif any(k in cleaned_query for k in ("海水", "盐水", "brine", "seawater")):
                chloride_ppm = 19500.0
            elif "盐酸" in cleaned_query or "hcl" in cleaned_query.lower():
                chloride_ppm = 15000.0

        temp_c: float | None = None
        t_m = _TEMP_RE.search(cleaned_query)
        if t_m:
            temp_c = float(t_m.group(1))
        elif "高温" in cleaned_query:
            temp_c = 120.0

        ph_val: float | None = None
        ph_m = _PH_RE.search(cleaned_query)
        if ph_m:
            ph_val = float(ph_m.group(1))
        elif any(k in cleaned_query for k in ("强酸", "盐酸", "硫酸", "hcl", "h2so4")):
            ph_val = 1.0

        primary_um = conversions[0].absolute_micron_um if conversions else None
        return NormalizedFilterSpec(
            cleaned_query=cleaned_query,
            micron_specs=tuple(conversions),
            primary_micron_um=primary_um,
            alloy_candidates=tuple(alloys),
            media_form=media_form,
            operating_chloride_ppm=chloride_ppm,
            operating_temp_c=temp_c,
            operating_ph=ph_val,
            diagnostics=tuple(dict.fromkeys(diagnostics)),
        )

    @staticmethod
    def get_alloy_spec(canonical_code: str) -> AlloyGradeSpec | None:
        return ALLOY_SPECS.get(canonical_code)
