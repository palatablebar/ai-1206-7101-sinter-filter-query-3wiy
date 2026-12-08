"""End-to-end integration tests covering coordinator, CLI, sample_data, and HTTP API."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from sinter_filter_query.cli import main as cli_main
from sinter_filter_query.rewrite_coordinator import RewriteCoordinator
from sinter_filter_query.server import create_server


class TestEndToEndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "e2e.sqlite"
        self.coord = RewriteCoordinator(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_dirty_sample_queries_end_to_end_and_audit_chain(self) -> None:
        demo = self.coord.run_demo()
        self.assertEqual(demo["query_count"], 5)
        self.assertTrue(demo["audit_valid"])
        by_id = {item["case_id"]: item["result"] for item in demo["queries"]}

        self.assertTrue(by_id["Q-BOM-FULLWIDTH"]["offset_roundtrip_ok"])
        self.assertTrue(by_id["Q-BOM-FULLWIDTH"]["chloride_gate"]["allowed"])
        self.assertEqual(by_id["Q-BOM-FULLWIDTH"]["calibration"]["candidates"][0]["alloy"], "Ti-GR2")

        self.assertFalse(by_id["Q-COMBINING-EMOJI"]["chloride_gate"]["allowed"])
        self.assertIn("SS316L", by_id["Q-COMBINING-EMOJI"]["chloride_gate"]["blocked_candidates"])

        self.assertTrue(by_id["Q-OOD-GIBBERISH"]["calibration"]["is_ood_rejected"])
        self.assertEqual(demo["edition_publish"]["active_version"], 2)
        self.assertEqual(demo["eval_summary"]["empty_relevant_count"], 1)
        self.assertEqual(demo["eval_summary"]["all_negative_count"], 1)

    def test_degraded_demo_exercises_unwritable_path_and_stale_lock(self) -> None:
        degraded = self.coord.run_degraded_demo()
        self.assertEqual(degraded["vault_status"]["storage_mode"], "degraded_memory")
        self.assertEqual(degraded["overlap_conflicts_detected"], 1)
        self.assertTrue(degraded["extreme_logits_finite"])
        self.assertEqual(degraded["stale_lock_rejected_code"], "STALE_VERSION_CONFLICT")
        self.assertTrue(degraded["ood_rejected"])

    def test_cli_subcommands_demo_degraded_and_rewrite(self) -> None:
        rc_demo = cli_main(["--db", str(self.db_path), "demo"])
        rc_deg = cli_main(["degraded"])
        rc_rw = cli_main(["--db", str(self.db_path), "rewrite", "--query", "40微米 哈氏合金C276"])
        self.assertEqual(rc_demo, 0)
        self.assertEqual(rc_deg, 0)
        self.assertEqual(rc_rw, 0)

    def test_http_api_routes_and_bad_json_handling(self) -> None:
        server = create_server(host="127.0.0.1", port=0, coordinator=self.coord)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/sinter/rewrite",
                data=json.dumps({"query": "300目钛棒 2000ppm Cl- 120℃"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["calibration"]["candidates"][0]["alloy"], "Ti-GR2")

            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/sinter/rewrite",
                data=b"{not-valid-json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                urllib.request.urlopen(bad_req, timeout=3)
            self.assertEqual(err_ctx.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()

    def test_http_edition_publish_stale_conflict_and_rollback(self) -> None:
        server = create_server(host="127.0.0.1", port=0, coordinator=self.coord)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/editions/state", timeout=3) as resp:
                state = json.loads(resp.read().decode("utf-8"))
            v1_hash = state["config_hash"]
            payload = self.coord.dict_vault.get_active_edition().payload

            pub_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/editions/publish",
                data=json.dumps(
                    {
                        "expected_version": 1,
                        "edition_tag": "http-v2",
                        "payload": {"alloy_synonyms": [], "sku_index": payload.get("sku_index", [])},
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(pub_req, timeout=3) as resp:
                pub_body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(pub_body["active_version"], 2)

            stale_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/editions/publish",
                data=json.dumps({"expected_version": 1, "edition_tag": "stale", "payload": {}}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as conflict_err:
                urllib.request.urlopen(stale_req, timeout=3)
            self.assertEqual(conflict_err.exception.code, 409)

            rb_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/editions/rollback",
                data=json.dumps({"expected_version": 2, "target_version": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(rb_req, timeout=3) as resp:
                rb_body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(rb_body["active_version"], 3)
            self.assertEqual(rb_body["config_hash"], v1_hash)
        finally:
            server.shutdown()
            server.server_close()

    def test_http_routes_eval_audit_and_missing_param_400(self) -> None:
        server = create_server(host="127.0.0.1", port=0, coordinator=self.coord)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))["routes"]
            self.assertGreaterEqual(len(routes), 10)

            eval_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/eval/probe",
                data=json.dumps({}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(eval_req, timeout=3) as resp:
                ev = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(ev["empty_relevant_count"], 1)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/audit/chain", timeout=3) as resp:
                audit = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(audit["verification"]["valid"])

            missing_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/sinter/normalize",
                data=json.dumps({"unexpected": "val"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as bad_err:
                urllib.request.urlopen(missing_req, timeout=3)
            self.assertEqual(bad_err.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
