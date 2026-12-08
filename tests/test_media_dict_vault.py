"""Unit tests for media_dict_vault."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sinter_filter_query.alloy_alias_dag import AlloyAliasDagService
from sinter_filter_query.chloride_gate import ChlorideGateService
from sinter_filter_query.media_dict_vault import (
    MediaDictVaultService,
    PublishRequest,
    StaleVersionError,
)
from sinter_filter_query.sinter_audit_log import SinterAuditLogService
from sinter_filter_query.sinter_wal_vault import SinterWalVault


class TestMediaDictVault(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "vault.sqlite"
        self.wal = SinterWalVault(self.db_path)
        self.dag = AlloyAliasDagService()
        self.gate = ChlorideGateService()
        self.audit = SinterAuditLogService(self.wal)
        self.vault_svc = MediaDictVaultService(
            vault=self.wal,
            alloy_dag_service=self.dag,
            chloride_gate_service=self.gate,
            audit_log_service=self.audit,
        )
        self.seed_payload = {
            "alloy_synonyms": [{"source": "316L", "target": "SS316L", "log_prob": -0.05, "safety_rank": 30}],
            "sku_index": [],
        }

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_wal_mode_enabled_and_idempotent_seed(self) -> None:
        self.assertTrue(self.wal.status.wal_enabled)
        ed1 = self.vault_svc.seed_if_empty(self.seed_payload)
        ed2 = self.vault_svc.seed_if_empty({"alloy_synonyms": []})
        self.assertEqual(ed1.version, 1)
        self.assertEqual(ed1.config_hash, ed2.config_hash)
        self.assertTrue(self.wal.verify_integrity()["ok"])

    def test_optimistic_lock_rejects_stale_expected_version(self) -> None:
        ed1 = self.vault_svc.seed_if_empty(self.seed_payload)
        res = self.vault_svc.publish_edition(
            PublishRequest(
                expected_version=ed1.version,
                edition_tag="v2-update",
                payload={"alloy_synonyms": [{"source": "钛棒", "target": "Ti-GR2", "log_prob": -0.1, "safety_rank": 80}]},
            )
        )
        self.assertEqual(res.active_version, 2)
        with self.assertRaises(StaleVersionError) as ctx:
            self.vault_svc.publish_edition(
                PublishRequest(
                    expected_version=1,
                    edition_tag="stale-commit",
                    payload={"alloy_synonyms": []},
                )
            )
        self.assertEqual(ctx.exception.error_code, "STALE_VERSION_CONFLICT")
        self.assertEqual(ctx.exception.actual_version, 2)

    def test_publish_broadcasts_invalidation_to_three_downstream_modules(self) -> None:
        ed1 = self.vault_svc.seed_if_empty(self.seed_payload)
        self.dag.beam_rewrite("316L", self.seed_payload["alloy_synonyms"], config_hash=ed1.config_hash)
        self.gate.compile_rules(
            [
                {
                    "rule_id": "R1",
                    "domain": "d1",
                    "blocked_alloys": ["SS316L"],
                    "required_alloys": ["Ti-GR2"],
                    "effective_start_utc": "2026-01-01T00:00:00Z",
                    "effective_end_utc": "2027-01-01T00:00:00Z",
                }
            ],
            config_hash=ed1.config_hash,
        )
        self.audit.get_summary(ed1.config_hash)

        res = self.vault_svc.publish_edition(
            PublishRequest(
                expected_version=1,
                edition_tag="v2-canary",
                payload={"alloy_synonyms": [{"source": "C276", "target": "Hastelloy-C276", "log_prob": -0.05, "safety_rank": 95}]},
                canary_pct=20,
            )
        )
        self.assertEqual(res.invalidated_modules["alloy_alias_dag"], 2)
        self.assertEqual(res.invalidated_modules["chloride_gate"], 1)
        self.assertEqual(res.invalidated_modules["sinter_audit_log"], 1)
        self.assertEqual(self.dag.cache_status()["active_config_hash"], res.config_hash)
        self.assertEqual(self.gate.cache_status()["active_config_hash"], res.config_hash)
        self.assertEqual(self.audit.cache_status()["active_config_hash"], res.config_hash)

    def test_rollback_restores_prior_config_hash_and_keeps_monotonic_version(self) -> None:
        ed1 = self.vault_svc.seed_if_empty(self.seed_payload)
        self.vault_svc.publish_edition(
            PublishRequest(expected_version=1, edition_tag="v2-bad", payload={"alloy_synonyms": []})
        )
        rb = self.vault_svc.rollback_edition(expected_version=2, target_version=1, author="reviewer")
        self.assertEqual(rb.active_version, 3)
        self.assertEqual(rb.config_hash, ed1.config_hash)
        self.assertEqual(self.vault_svc.get_active_edition().payload, ed1.payload)

    def test_canary_percentage_bounds_validation(self) -> None:
        self.vault_svc.seed_if_empty(self.seed_payload)
        with self.assertRaises(ValueError):
            self.vault_svc.publish_edition(
                PublishRequest(expected_version=1, edition_tag="bad-canary", payload={}, canary_pct=0)
            )
        with self.assertRaises(ValueError):
            self.vault_svc.publish_edition(
                PublishRequest(expected_version=1, edition_tag="bad-canary-hi", payload={}, canary_pct=150)
            )

    def test_unwritable_parent_file_triggers_degraded_memory_fallback(self) -> None:
        blocker = Path(self.tmpdir.name) / "regular_blocker_file"
        blocker.write_text("blocker", encoding="utf-8")
        degraded_wal = SinterWalVault(blocker / "nested.sqlite")
        self.assertTrue(degraded_wal.is_degraded)
        self.assertEqual(degraded_wal.status.storage_mode, "degraded_memory")
        degraded_svc = MediaDictVaultService(
            vault=degraded_wal,
            alloy_dag_service=AlloyAliasDagService(),
            chloride_gate_service=ChlorideGateService(),
            audit_log_service=SinterAuditLogService(degraded_wal),
        )
        ed1 = degraded_svc.seed_if_empty(self.seed_payload)
        self.assertEqual(ed1.version, 1)
        pub = degraded_svc.publish_edition(
            PublishRequest(expected_version=1, edition_tag="mem-v2", payload={"alloy_synonyms": []})
        )
        self.assertEqual(pub.storage_mode, "degraded_memory")
        self.assertEqual(pub.active_version, 2)


if __name__ == "__main__":
    unittest.main()
