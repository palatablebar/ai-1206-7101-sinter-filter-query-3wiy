"""Unit tests for sinter_audit_log."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from sinter_filter_query.sinter_audit_log import SinterAuditLogService
from sinter_filter_query.sinter_wal_vault import SinterWalVault


class TestSinterAuditLog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.wal = SinterWalVault(Path(self.tmpdir.name) / "audit.sqlite")
        self.audit = SinterAuditLogService(self.wal)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_append_and_verify_intact_sha256_chain(self) -> None:
        self.audit.append_event("QUERY_REWRITE", "hash-1", {"query": "300目钛棒"})
        self.audit.append_event("EDITION_PUBLISH", "hash-2", {"version": 2})
        self.audit.append_event("QUERY_REWRITE", "hash-2", {"query": "5um 316L"})

        check = self.audit.verify_chain()
        self.assertTrue(check.valid)
        self.assertEqual(check.total_records, 3)
        self.assertEqual(check.reason, "CHAIN_INTACT")

    def test_verify_chain_detects_payload_tampering(self) -> None:
        self.audit.append_event("QUERY_REWRITE", "hash-1", {"top_sku": "SF-TI2-030U"})
        self.audit.append_event("QUERY_REWRITE", "hash-1", {"top_sku": "SF-C276-040U"})
        records = self.audit.list_records()
        tampered = list(records)
        tampered[0] = dataclasses.replace(tampered[0], payload={"top_sku": "SF-304-050M"})

        check = self.audit.verify_chain(tampered)
        self.assertFalse(check.valid)
        self.assertEqual(check.broken_seq, 1)
        self.assertEqual(check.reason, "ENTRY_HASH_TAMPERED")

    def test_verify_chain_detects_prev_hash_break_and_seq_gap(self) -> None:
        self.audit.append_event("QUERY_REWRITE", "hash-1", {"step": 1})
        self.audit.append_event("QUERY_REWRITE", "hash-1", {"step": 2})
        records = self.audit.list_records()

        broken_prev = [records[0], dataclasses.replace(records[1], prev_hash="f" * 64)]
        c1 = self.audit.verify_chain(broken_prev)
        self.assertFalse(c1.valid)
        self.assertEqual(c1.broken_seq, 2)
        self.assertEqual(c1.reason, "PREV_HASH_MISMATCH")

        seq_gap = [records[1]]
        c2 = self.audit.verify_chain(seq_gap)
        self.assertFalse(c2.valid)
        self.assertEqual(c2.reason, "SEQUENCE_GAP_EXPECTED_1_GOT_2")

    def test_config_hash_summary_cache_and_invalidation(self) -> None:
        self.audit.append_event("QUERY_REWRITE", "cfg-v1", {"q": "a"})
        s1, hit1 = self.audit.get_summary("cfg-v1")
        s2, hit2 = self.audit.get_summary("cfg-v1")
        self.assertFalse(hit1)
        self.assertTrue(hit2)
        self.assertEqual(s1["head_hash"], s2["head_hash"])

        evicted = self.audit.invalidate_cache("cfg-v2")
        self.assertEqual(evicted, 1)
        self.assertEqual(self.audit.cache_status()["active_config_hash"], "cfg-v2")

    def test_atomic_json_export_writes_valid_payload_without_temp_leftover(self) -> None:
        self.audit.append_event("QUERY_REWRITE", "cfg-v1", {"query": "40微米 哈氏合金"})
        export_file = Path(self.tmpdir.name) / "exports" / "audit.json"
        receipt = self.audit.export_atomic_json(export_file, config_hash="cfg-v1")
        self.assertTrue(export_file.is_file())
        self.assertTrue(receipt.chain_valid)
        self.assertEqual(receipt.record_count, 1)

        loaded = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertTrue(loaded["verification"]["valid"])
        self.assertEqual(len(loaded["records"]), 1)
        leftovers = [p for p in export_file.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_degraded_memory_audit_fallback_on_unwritable_path(self) -> None:
        blocker = Path(self.tmpdir.name) / "blocker_file"
        blocker.write_text("file", encoding="utf-8")
        bad_wal = SinterWalVault(blocker / "nested.sqlite")
        mem_audit = SinterAuditLogService(bad_wal)
        mem_audit.append_event("DEGRADED_EVENT", "cfg-mem", {"ok": True})
        check = mem_audit.verify_chain()
        self.assertTrue(check.valid)
        self.assertEqual(check.total_records, 1)


if __name__ == "__main__":
    unittest.main()
