"""Unit tests for pore_micron_norm."""

from __future__ import annotations

import unittest

from sinter_filter_query.pore_micron_norm import PoreMicronNormService


class TestPoreMicronNorm(unittest.TestCase):
    def setUp(self) -> None:
        self.norm = PoreMicronNormService()

    def test_exact_mesh_to_micron_and_dp_grade(self) -> None:
        spec = self.norm.normalize("300目 钛棒 2000ppm cl- 120°c")
        self.assertEqual(spec.media_form, "sintered_powder")
        self.assertEqual(spec.primary_micron_um, 30.0)
        self.assertEqual(spec.micron_specs[0].pressure_drop_grade, "DP-LOW")
        self.assertIn("Ti-GR2", spec.alloy_candidates)
        self.assertEqual(spec.operating_chloride_ppm, 2000.0)
        self.assertEqual(spec.operating_temp_c, 120.0)
        med = self.norm.normalize("500目 钛粉滤芯")
        self.assertEqual(med.micron_specs[0].pressure_drop_grade, "DP-MED")

    def test_interpolated_nonstandard_mesh_logs_diagnostic(self) -> None:
        spec = self.norm.normalize("350目 烧结网")
        self.assertEqual(spec.media_form, "sintered_mesh")
        self.assertIn("INFO_INTERPOLATED_MESH", spec.diagnostics)
        self.assertIsNotNone(spec.primary_micron_um)
        assert spec.primary_micron_um is not None
        self.assertGreater(spec.primary_micron_um, 32.0)
        self.assertLess(spec.primary_micron_um, 38.0)

    def test_pleated_form_lowers_pressure_drop_vs_powder(self) -> None:
        powder = self.norm.normalize("5um 钛粉滤芯").micron_specs[0]
        pleated = self.norm.normalize("5um 316l折波").micron_specs[0]
        self.assertLess(pleated.estimated_dp_kpa_at_1m3h, powder.estimated_dp_kpa_at_1m3h)
        self.assertGreater(pleated.porosity_pct, powder.porosity_pct)
        self.assertEqual(powder.bubble_point_kpa, pleated.bubble_point_kpa)

    def test_negative_or_zero_micron_emits_diagnostic(self) -> None:
        spec = self.norm.normalize("0um -5目 哈氏合金c276")
        self.assertIn("ERR_ZERO_OR_NEGATIVE_MICRON", spec.diagnostics)
        self.assertIn("ERR_ZERO_OR_NEGATIVE_MESH", spec.diagnostics)
        self.assertIsNone(spec.primary_micron_um)
        self.assertEqual(spec.alloy_candidates, ("Hastelloy-C276",))

    def test_conflicting_micron_specs_diagnostic(self) -> None:
        spec = self.norm.normalize("5um 40微米 蒙乃尔")
        self.assertIn("WARN_CONFLICTING_MICRON_SPECS", spec.diagnostics)
        self.assertEqual(len(spec.micron_specs), 2)
        self.assertEqual(spec.alloy_candidates, ("Monel-400",))

    def test_seawater_and_hcl_condition_inference(self) -> None:
        sea = self.norm.normalize("20um 316l 海水 高温")
        self.assertEqual(sea.operating_chloride_ppm, 19500.0)
        self.assertEqual(sea.operating_temp_c, 120.0)
        acid = self.norm.normalize("10um c276 3.5%盐酸 ph1.2")
        self.assertEqual(acid.operating_chloride_ppm, 35000.0)
        self.assertEqual(acid.operating_ph, 1.2)
        grade = self.norm.get_alloy_spec("Hastelloy-C276")
        self.assertIsNotNone(grade)
        assert grade is not None
        self.assertEqual(grade.corrosion_class, 5)


if __name__ == "__main__":
    unittest.main()
