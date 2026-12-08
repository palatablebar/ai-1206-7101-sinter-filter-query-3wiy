"""Integration tests for sourcing_selection via RewriteCoordinator and the HTTP API."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from sinter_filter_query.rewrite_coordinator import RewriteCoordinator
from sinter_filter_query.server import create_server


class TestSourcingCoordinator(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "sourcing_e2e.sqlite"
        self.coord = RewriteCoordinator(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_auto_extracted_conflicting_inquiry_and_confirmation_revision(self) -> None:
        opened = self.coord.open_sourcing_case(
            case_id="INQ-E2E-1",
            raw_inquiry="300目 5um 烧结网",
        )
        self.assertTrue(opened["precision_conflict"])
        kinds = {c["kind"] for c in opened["claims"]}
        self.assertEqual(kinds, {"mesh", "micron"})
        # Deep conflict: no SKU safe for stocking before confirmation.
        self.assertEqual(opened["procurement_summary"]["STOCK_REFERENCE"], [])
        self.assertTrue(opened["procurement_summary"]["HOLD_PENDING_CONFIRMATION"])

        confirmed = self.coord.confirm_sourcing_case(
            case_id="INQ-E2E-1",
            confirmed_kind="micron",
            confirmed_value=5.0,
        )
        self.assertEqual(confirmed["revision"], 1)
        self.assertEqual(confirmed["case_status"], "CONFIRMED")
        self.assertIn("SF-316L-005P", confirmed["procurement_summary"]["PURCHASE_READY"])

        original = self.coord.get_sourcing_case("INQ-E2E-1", revision=0)
        self.assertEqual(original["case_status"], "OPEN_PENDING_CONFIRMATION")
        self.assertTrue(
            any(d["disposition"] == "HOLD_PENDING_CONFIRMATION" for d in original["dispositions"])
        )
        history = self.coord.list_sourcing_revisions("INQ-E2E-1")
        self.assertEqual([r["revision"] for r in history["revisions"]], [0, 1])

        chain = self.coord.get_audit_chain()
        self.assertTrue(chain["verification"]["valid"])
        self.assertTrue(
            any(r["event_type"] == "SOURCING_CASE_OPENED" for r in chain["records"])
        )
        self.assertTrue(
            any(r["event_type"] == "SOURCING_CASE_CONFIRMED" for r in chain["records"])
        )

    def test_hard_cap_blocks_over_limit_sku_through_coordinator(self) -> None:
        opened = self.coord.open_sourcing_case(
            case_id="INQ-E2E-CAP",
            raw_inquiry="300目 烧结网",
            absolute_pore_cap_um=25.0,
        )
        rejected = opened["procurement_summary"]["REJECTED_ABSOLUTE_PORE_CAP"]
        # 40um and 30um SKUs exceed the 25um cap; 25um itself (inclusive) must not be rejected.
        self.assertIn("SF-C276-040U", rejected)
        self.assertNotIn("SF-M400-025U", rejected)
        disposition_map = {d["sku_id"]: d for d in opened["dispositions"]}
        self.assertTrue(disposition_map["SF-C276-040U"]["cap_violation"])
        self.assertFalse(disposition_map["SF-M400-025U"]["cap_violation"])


class TestSourcingHttpApi(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.coord = RewriteCoordinator(db_path=Path(self.tmpdir.name) / "http.sqlite")
        self.server = create_server(host="127.0.0.1", port=0, coordinator=self.coord)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()

    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_sourcing_open_confirm_and_history_routes(self) -> None:
        opened = self._post(
            "/api/sourcing/cases",
            {
                "case_id": "INQ-HTTP-1",
                "raw_inquiry": "300目 5um 烧结网",
                "absolute_pore_cap_um": 40.0,
            },
        )
        self.assertTrue(opened["precision_conflict"])
        self.assertTrue(
            any(d["cap_violation"] for d in opened["dispositions"])
        )

        confirmed = self._post(
            "/api/sourcing/cases/confirm",
            {"case_id": "INQ-HTTP-1", "confirmed_kind": "micron", "confirmed_value": 5.0},
        )
        self.assertEqual(confirmed["revision"], 1)
        self.assertTrue(confirmed["procurement_summary"]["PURCHASE_READY"])

        latest = self._get("/api/sourcing/cases?case_id=INQ-HTTP-1")
        self.assertEqual(latest["revision"], 1)
        rev0 = self._get("/api/sourcing/cases?case_id=INQ-HTTP-1&revision=0")
        self.assertEqual(rev0["case_status"], "OPEN_PENDING_CONFIRMATION")
        history = self._get("/api/sourcing/cases?case_id=INQ-HTTP-1&all_revisions=true")
        self.assertEqual(len(history["revisions"]), 2)

    def test_sourcing_unknown_case_returns_404_and_missing_param_400(self) -> None:
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/api/sourcing/cases?case_id=MISSING", timeout=3
            )
            self.fail("expected HTTPError")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 404)
            self.assertEqual(json.loads(exc.read().decode("utf-8"))["code"], "SOURCING_CASE_NOT_FOUND")

        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/api/sourcing/cases", timeout=3
            )
            self.fail("expected HTTPError")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)


if __name__ == "__main__":
    unittest.main()
