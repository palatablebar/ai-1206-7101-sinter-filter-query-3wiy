"""Unit tests for sourcing_selection: conflict dispositions, order invariance, hard cap, revisions."""

from __future__ import annotations

import random
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from sinter_filter_query.pore_micron_norm import PoreMicronNormService
from sinter_filter_query.sinter_audit_log import SinterAuditLogService
from sinter_filter_query.sinter_wal_vault import SinterWalVault
from sinter_filter_query.sourcing_selection import (
    CASE_CONFIRMED,
    CASE_OPEN,
    HOLD_PENDING_CONFIRMATION,
    NOT_CANDIDATE,
    PURCHASE_READY,
    STOCK_REFERENCE,
    CaseAlreadyConfirmedError,
    CaseNotFoundError,
    SourcingSelectionService,
)

# 300目 sintered_mesh -> 42um abs; a 5um micron claim is in deep conflict with it
# (match bands [29.4,54.6] and [3.5,6.5] do not intersect -> nothing can be safely pre-stocked).
MESH_MICRON_CONFLICT_CLAIMS = [
    {"claim_id": "mesh-1", "kind": "mesh", "value": 300.0, "media_form": "sintered_mesh"},
    {"claim_id": "um-1", "kind": "micron", "value": 5.0, "media_form": "sintered_mesh"},
]

# Mild conflict: 42um vs 35um (ratio 1.2 > 1.15). Bands [29.4,54.6] and [24.5,45.5]
# intersect on [29.4,45.5], so a 40um SKU fits both interpretations.
MESH_MICRON_MILD_CONFLICT_CLAIMS = [
    {"claim_id": "mesh-1", "kind": "mesh", "value": 300.0, "media_form": "sintered_mesh"},
    {"claim_id": "um-1", "kind": "micron", "value": 35.0, "media_form": "sintered_mesh"},
]

SKU_ROWS = [
    {"sku_id": "SF-C276-040U", "alloy": "Hastelloy-C276", "micron_um": 40.0, "form": "sintered_mesh"},
    {"sku_id": "SF-M400-025U", "alloy": "Monel-400", "micron_um": 25.0, "form": "sintered_mesh"},
    {"sku_id": "SF-316L-020M", "alloy": "SS316L", "micron_um": 20.0, "form": "sintered_mesh"},
    {"sku_id": "SF-316L-005P", "alloy": "SS316L", "micron_um": 5.0, "form": "pleated_mesh"},
    {"sku_id": "SF-TI2-005U", "alloy": "Ti-GR2", "micron_um": 5.0, "form": "sintered_powder"},
    {"sku_id": "SF-TI2-030U", "alloy": "Ti-GR2", "micron_um": 30.0, "form": "sintered_powder"},
]


class TestSourcingSelection(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.wal = SinterWalVault(Path(self.tmpdir.name) / "sourcing.sqlite")
        self.audit = SinterAuditLogService(self.wal)
        self.micron_norm = PoreMicronNormService()
        self.svc = SourcingSelectionService(
            vault=self.wal,
            micron_norm=self.micron_norm,
            audit_log=self.audit,
            conflict_threshold=1.15,
            match_band_pct=0.30,
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _open(self, case_id: str = "CASE-1", **kwargs):
        params = {
            "case_id": case_id,
            "raw_inquiry": "300目 5um 烧结网",
            "claims": MESH_MICRON_CONFLICT_CLAIMS,
            "config_hash": "hash-test-1",
            "sku_rows": SKU_ROWS,
            "media_form": "sintered_mesh",
        }
        params.update(kwargs)
        return self.svc.open_case(**params)

    def test_conflicting_mesh_micron_splits_stock_vs_hold_with_reasons(self) -> None:
        # Mild conflict with intersecting bands: the 40um SKU is safe under both interpretations.
        snap = self.svc.open_case(
            case_id="CASE-MILD",
            raw_inquiry="300目 35um 烧结网",
            claims=MESH_MICRON_MILD_CONFLICT_CLAIMS,
            config_hash="hash-test-1",
            sku_rows=SKU_ROWS,
            media_form="sintered_mesh",
        )
        self.assertEqual(snap.case_status, CASE_OPEN)
        self.assertTrue(snap.precision_conflict)
        self.assertIn("MESH_MICRON_MISMATCH", snap.reason_codes)
        by_sku = {d.sku_id: d for d in snap.dispositions}
        # 300目 -> 42um band [29.4, 54.6]; 35um band [24.5, 45.5]; 40um/30um inside both.
        self.assertEqual(by_sku["SF-C276-040U"].disposition, STOCK_REFERENCE)
        self.assertEqual(by_sku["SF-C276-040U"].reason_code, "FITS_BOTH_INTERPRETATIONS")
        self.assertEqual(by_sku["SF-TI2-030U"].disposition, STOCK_REFERENCE)
        # 20um is below both lower edges; 25um fits only the 35um band; 5um misses both.
        self.assertEqual(by_sku["SF-316L-020M"].disposition, NOT_CANDIDATE)
        self.assertEqual(by_sku["SF-M400-025U"].disposition, HOLD_PENDING_CONFIRMATION)
        self.assertEqual(by_sku["SF-M400-025U"].reason_code, "FITS_MICRON_INTERPRETATION_ONLY")
        self.assertEqual(by_sku["SF-316L-005P"].disposition, NOT_CANDIDATE)
        # Every disposition must carry a human-readable reason.
        self.assertTrue(all(d.reason for d in snap.dispositions))
        self.assertIn("SF-C276-040U", snap.procurement_summary[STOCK_REFERENCE])
        self.assertIn("SF-M400-025U", snap.procurement_summary[HOLD_PENDING_CONFIRMATION])

    def test_one_sided_match_is_held_pending_confirmation(self) -> None:
        # 300目 -> 42um band [29.4, 54.6]; 25um band [17.5, 32.5]. Overlap [29.4, 32.5].
        # 30um SKU fits both; 40um only the mesh side; 20um only the micron side.
        snap = self.svc.open_case(
            case_id="CASE-ONESIDED",
            raw_inquiry="300目 25um 烧结网",
            claims=[
                {"claim_id": "mesh-1", "kind": "mesh", "value": 300.0, "media_form": "sintered_mesh"},
                {"claim_id": "um-1", "kind": "micron", "value": 25.0, "media_form": "sintered_mesh"},
            ],
            config_hash="hash-test-1",
            sku_rows=SKU_ROWS,
            media_form="sintered_mesh",
        )
        self.assertTrue(snap.precision_conflict)
        by_sku = {d.sku_id: d for d in snap.dispositions}
        self.assertEqual(by_sku["SF-TI2-030U"].disposition, STOCK_REFERENCE)
        self.assertEqual(by_sku["SF-C276-040U"].disposition, HOLD_PENDING_CONFIRMATION)
        self.assertEqual(by_sku["SF-C276-040U"].reason_code, "FITS_MESH_INTERPRETATION_ONLY")
        self.assertEqual(by_sku["SF-316L-020M"].disposition, HOLD_PENDING_CONFIRMATION)
        self.assertEqual(by_sku["SF-316L-020M"].reason_code, "FITS_MICRON_INTERPRETATION_ONLY")
        self.assertIn("SF-C276-040U", snap.procurement_summary[HOLD_PENDING_CONFIRMATION])
        self.assertIn("SF-316L-020M", snap.procurement_summary[HOLD_PENDING_CONFIRMATION])

    def test_deep_conflict_with_disjoint_bands_allows_no_safe_stock_reference(self) -> None:
        # When the two interpretations cannot share a single SKU, the system must not guess:
        # no SKU may be promoted to STOCK_REFERENCE even though the stocking window is closing.
        snap = self._open()
        self.assertTrue(snap.precision_conflict)
        self.assertEqual(snap.procurement_summary[STOCK_REFERENCE], [])
        by_sku = {d.sku_id: d for d in snap.dispositions}
        self.assertEqual(by_sku["SF-C276-040U"].disposition, HOLD_PENDING_CONFIRMATION)
        self.assertEqual(by_sku["SF-C276-040U"].reason_code, "FITS_MESH_INTERPRETATION_ONLY")
        self.assertEqual(by_sku["SF-316L-005P"].disposition, HOLD_PENDING_CONFIRMATION)
        self.assertEqual(by_sku["SF-316L-005P"].reason_code, "FITS_MICRON_INTERPRETATION_ONLY")
        self.assertEqual(by_sku["SF-M400-025U"].disposition, NOT_CANDIDATE)

    def test_same_specs_in_any_order_produce_identical_disposition(self) -> None:
        shuffled_claims = list(reversed(MESH_MICRON_CONFLICT_CLAIMS))
        snap_a = self._open("CASE-A")
        snap_b = self.svc.open_case(
            case_id="CASE-B",
            raw_inquiry="5um 300目 烧结网",
            claims=shuffled_claims,
            config_hash="hash-test-1",
            sku_rows=list(reversed(SKU_ROWS)),
            media_form="sintered_mesh",
        )
        map_a = {d.sku_id: (d.disposition, d.reason_code) for d in snap_a.dispositions}
        map_b = {d.sku_id: (d.disposition, d.reason_code) for d in snap_b.dispositions}
        self.assertEqual(map_a, map_b)
        self.assertEqual(
            [i.interpretation_id for i in snap_a.interpretations],
            [i.interpretation_id for i in snap_b.interpretations],
        )
        # Interpretation absolute values must be identical regardless of input order.
        self.assertEqual(
            [i.absolute_micron_um for i in snap_a.interpretations],
            [i.absolute_micron_um for i in snap_b.interpretations],
        )

    def test_repeated_shuffles_are_deterministic(self) -> None:
        rng = random.Random(20261208)
        baseline = {d.sku_id: d.disposition for d in self._open("CASE-BASE").dispositions}
        for n in range(8):
            claims = MESH_MICRON_CONFLICT_CLAIMS[:]
            rows = SKU_ROWS[:]
            rng.shuffle(claims)
            rng.shuffle(rows)
            snap = self.svc.open_case(
                case_id=f"CASE-SHUFFLE-{n}",
                raw_inquiry="shuffled",
                claims=claims,
                config_hash="hash-test-1",
                sku_rows=rows,
                media_form="sintered_mesh",
            )
            self.assertEqual(
                baseline, {d.sku_id: d.disposition for d in snap.dispositions}
            )

    def test_agreed_mesh_micron_claims_are_not_flagged_conflict(self) -> None:
        # 300目 sintered_mesh -> 42um; 40um micron claim is within 15% -> agreed.
        snap = self.svc.open_case(
            case_id="CASE-AGREE",
            raw_inquiry="300目 40um 烧结网",
            claims=[
                {"claim_id": "m1", "kind": "mesh", "value": 300.0, "media_form": "sintered_mesh"},
                {"claim_id": "u1", "kind": "micron", "value": 40.0, "media_form": "sintered_mesh"},
            ],
            config_hash="hash-test-1",
            sku_rows=SKU_ROWS,
            media_form="sintered_mesh",
        )
        self.assertFalse(snap.precision_conflict)
        self.assertIn("MESH_MICRON_AGREED", snap.reason_codes)
        by_sku = {d.sku_id: d for d in snap.dispositions}
        self.assertEqual(by_sku["SF-C276-040U"].disposition, STOCK_REFERENCE)
        self.assertNotIn(
            HOLD_PENDING_CONFIRMATION,
            {d.disposition for d in snap.dispositions},
        )

    def test_hard_absolute_pore_cap_rejects_even_at_rounding_boundary(self) -> None:
        # Cap at 25um: a 25.0um SKU is allowed (inclusive), anything strictly above is rejected.
        snap = self._open(case_id="CASE-CAP", absolute_pore_cap_um=25.0)
        by_sku = {d.sku_id: d for d in snap.dispositions}
        self.assertTrue(by_sku["SF-M400-025U"].cap_violation is False)
        self.assertNotEqual(by_sku["SF-M400-025U"].reason_code, "REJECTED_ABSOLUTE_PORE_CAP")
        self.assertTrue(by_sku["SF-C276-040U"].cap_violation)
        self.assertEqual(by_sku["SF-C276-040U"].reason_code, "REJECTED_ABSOLUTE_PORE_CAP")
        self.assertEqual(by_sku["SF-C276-040U"].disposition, NOT_CANDIDATE)
        self.assertIn("SF-C276-040U", snap.procurement_summary["REJECTED_ABSOLUTE_PORE_CAP"])
        # A cap-rejected SKU must never be purchasable/stockable.
        self.assertNotIn("SF-C276-040U", snap.procurement_summary[STOCK_REFERENCE])

    def test_decimal_boundary_no_float_rounding_escape(self) -> None:
        # sku = cap * (1 + 1e-9) would compare equal under sloppy float epsilon logic;
        # exact Decimal comparison must still reject it.
        cap = Decimal("20.0")
        boundary_rows = SKU_ROWS + [
            {"sku_id": "SF-EDGE-2000000002", "alloy": "Ti-GR2", "micron_um": 20.000000002, "form": "sintered_mesh"}
        ]
        snap = self.svc.open_case(
            case_id="CASE-EDGE",
            raw_inquiry="300目 烧结网 cap20",
            claims=[{"kind": "mesh", "value": 300.0, "media_form": "sintered_mesh"}],
            config_hash="hash-test-1",
            sku_rows=boundary_rows,
            media_form="sintered_mesh",
            absolute_pore_cap_um=cap,
        )
        by_sku = {d.sku_id: d for d in snap.dispositions}
        edge = by_sku["SF-EDGE-2000000002"]
        self.assertTrue(edge.cap_violation)
        self.assertEqual(edge.reason_code, "REJECTED_ABSOLUTE_PORE_CAP")
        # And the exactly-equal SKU (20.0) survives the cap check.
        equal = by_sku["SF-316L-020M"]
        self.assertFalse(equal.cap_violation)

    def test_confirm_appends_revision_but_keeps_original_disposition_queryable(self) -> None:
        opened = self._open("CASE-REV")
        self.assertEqual(opened.revision, 0)
        confirmed = self.svc.confirm_case(
            case_id="CASE-REV",
            confirmed_kind="micron",
            confirmed_value=5.0,
            config_hash="hash-test-1",
            sku_rows=SKU_ROWS,
        )
        self.assertEqual(confirmed.revision, 1)
        self.assertEqual(confirmed.case_status, CASE_CONFIRMED)
        self.assertEqual(confirmed.confirmed_absolute_micron_um, 5.0)
        by_sku = {d.sku_id: d for d in confirmed.dispositions}
        self.assertEqual(by_sku["SF-316L-005P"].disposition, PURCHASE_READY)
        self.assertEqual(by_sku["SF-316L-005P"].reason_code, "CONFIRMED_PRECISION_MATCH")
        # Revision 0 remains retrievable with the original hold/stock disposition.
        original = self.svc.get_snapshot("CASE-REV", revision=0)
        orig_by_sku = {d.sku_id: d for d in original.dispositions}
        self.assertEqual(orig_by_sku["SF-316L-005P"].disposition, HOLD_PENDING_CONFIRMATION)
        revisions = self.svc.list_revisions("CASE-REV")
        self.assertEqual([r.revision for r in revisions], [0, 1])

    def test_confirm_via_mesh_uses_shared_conversion_and_still_enforces_cap(self) -> None:
        self._open("CASE-MESH-CONF", absolute_pore_cap_um=45.0)
        confirmed = self.svc.confirm_case(
            case_id="CASE-MESH-CONF",
            confirmed_kind="mesh",
            confirmed_value=300.0,
            config_hash="hash-test-1",
            sku_rows=SKU_ROWS,
            media_form="sintered_mesh",
        )
        self.assertEqual(confirmed.confirmed_absolute_micron_um, 42.0)
        self.assertEqual(confirmed.confirmed_source, "mesh:300.0")
        by_sku = {d.sku_id: d for d in confirmed.dispositions}
        self.assertEqual(by_sku["SF-C276-040U"].disposition, PURCHASE_READY)
        # A 5um SKU is far from the confirmed 42um target and must not be purchasable.
        self.assertEqual(by_sku["SF-316L-005P"].reason_code, "CONFIRMED_PRECISION_MISMATCH")
        self.assertEqual(by_sku["SF-316L-005P"].disposition, NOT_CANDIDATE)

    def test_double_confirm_rejected(self) -> None:
        self._open("CASE-DUP")
        self.svc.confirm_case(
            case_id="CASE-DUP",
            confirmed_kind="micron",
            confirmed_value=5.0,
            config_hash="hash-test-1",
            sku_rows=SKU_ROWS,
        )
        with self.assertRaises(CaseAlreadyConfirmedError):
            self.svc.confirm_case(
                case_id="CASE-DUP",
                confirmed_kind="micron",
                confirmed_value=6.0,
                config_hash="hash-test-1",
                sku_rows=SKU_ROWS,
            )

    def test_unknown_case_and_bad_claims(self) -> None:
        with self.assertRaises(CaseNotFoundError):
            self.svc.get_snapshot("NOPE")
        with self.assertRaises(ValueError):
            self.svc.open_case(
                case_id="CASE-BAD",
                raw_inquiry="x",
                claims=[],
                config_hash="h",
                sku_rows=SKU_ROWS,
            )
        with self.assertRaises(ValueError):
            self.svc.open_case(
                case_id="CASE-BAD2",
                raw_inquiry="x",
                claims=[{"kind": "furlong", "value": 3.0}],
                config_hash="h",
                sku_rows=SKU_ROWS,
            )

    def test_audit_chain_records_open_and_confirm_events(self) -> None:
        self._open("CASE-AUD")
        self.svc.confirm_case(
            case_id="CASE-AUD",
            confirmed_kind="micron",
            confirmed_value=5.0,
            config_hash="hash-test-1",
            sku_rows=SKU_ROWS,
        )
        records = self.audit.list_records()
        event_types = [r.event_type for r in records]
        self.assertIn("SOURCING_CASE_OPENED", event_types)
        self.assertIn("SOURCING_CASE_CONFIRMED", event_types)
        verification = self.audit.verify_chain(records)
        self.assertTrue(verification.valid)
        open_payload = next(r for r in records if r.event_type == "SOURCING_CASE_OPENED").payload
        self.assertEqual(open_payload["case_id"], "CASE-AUD")
        self.assertIn("hold_skus", open_payload)

    def test_snapshots_persist_across_service_instances(self) -> None:
        self._open("CASE-PERSIST")
        second = SourcingSelectionService(
            vault=self.wal, micron_norm=self.micron_norm, audit_log=self.audit
        )
        snap = second.get_snapshot("CASE-PERSIST")
        self.assertEqual(snap.case_id, "CASE-PERSIST")
        self.assertEqual(snap.revision, 0)

    def test_alloy_scope_filters_out_of_scope_skus(self) -> None:
        snap = self._open(case_id="CASE-ALLOY", alloy_scope=("Ti-GR2",))
        by_sku = {d.sku_id: d for d in snap.dispositions}
        self.assertEqual(by_sku["SF-C276-040U"].reason_code, "ALLOY_OUT_OF_INQUIRY_SCOPE")
        self.assertEqual(by_sku["SF-C276-040U"].disposition, NOT_CANDIDATE)
        self.assertNotIn(
            "SF-C276-040U",
            snap.procurement_summary[STOCK_REFERENCE]
            + snap.procurement_summary[HOLD_PENDING_CONFIRMATION],
        )

    def test_degraded_memory_fallback_keeps_revisions(self) -> None:
        blocker = Path(self.tmpdir.name) / "blocker_file"
        blocker.write_text("file", encoding="utf-8")
        bad_wal = SinterWalVault(blocker / "nested.sqlite")
        self.assertEqual(bad_wal.status.storage_mode, "degraded_memory")
        mem_audit = SinterAuditLogService(bad_wal)
        svc = SourcingSelectionService(vault=bad_wal, micron_norm=self.micron_norm, audit_log=mem_audit)
        svc.open_case(
            case_id="CASE-MEM",
            raw_inquiry="300目 5um",
            claims=MESH_MICRON_CONFLICT_CLAIMS,
            config_hash="h",
            sku_rows=SKU_ROWS,
            media_form="sintered_mesh",
        )
        svc.confirm_case(
            case_id="CASE-MEM",
            confirmed_kind="micron",
            confirmed_value=5.0,
            config_hash="h",
            sku_rows=SKU_ROWS,
        )
        revisions = svc.list_revisions("CASE-MEM")
        self.assertEqual([r.revision for r in revisions], [0, 1])
        self.assertTrue(mem_audit.verify_chain().valid)


if __name__ == "__main__":
    unittest.main()
