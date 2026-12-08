"""SQLite WAL optimistic-lock dictionary versioning and downstream cache invalidation."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from sinter_filter_query.alloy_alias_dag.service import AlloyAliasDagService
from sinter_filter_query.chloride_gate.service import ChlorideGateService
from sinter_filter_query.media_dict_vault.contracts import (
    DictionaryEdition,
    PublishRequest,
    StaleVersionError,
    TransitionResult,
)
from sinter_filter_query.sinter_audit_log.service import SinterAuditLogService
from sinter_filter_query.sinter_wal_vault import SinterWalVault, canonical_json, utc_now_iso


class MediaDictVaultService:
    """Coordinates BEGIN IMMEDIATE dictionary versioning and cache invalidation broadcast."""

    SLOT_NAME = "primary"

    def __init__(
        self,
        vault: SinterWalVault,
        alloy_dag_service: AlloyAliasDagService | None = None,
        chloride_gate_service: ChlorideGateService | None = None,
        audit_log_service: SinterAuditLogService | None = None,
    ) -> None:
        self._vault = vault
        self._alloy_dag = alloy_dag_service
        self._chloride_gate = chloride_gate_service
        self._audit_log = audit_log_service
        self._mem_editions: dict[int, DictionaryEdition] = {}
        self._mem_active_version: int = 0

    @staticmethod
    def compute_config_hash(payload: dict[str, Any]) -> str:
        """Compute deterministic SHA-256 fingerprint for a dictionary payload."""
        return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:24]

    def attach_subscribers(
        self,
        alloy_dag_service: AlloyAliasDagService,
        chloride_gate_service: ChlorideGateService,
        audit_log_service: SinterAuditLogService,
    ) -> None:
        """Bind downstream service instances for invalidation broadcast."""
        self._alloy_dag = alloy_dag_service
        self._chloride_gate = chloride_gate_service
        self._audit_log = audit_log_service

    def broadcast_invalidation(self, new_config_hash: str) -> dict[str, int]:
        """Invalidate alloy_alias_dag, chloride_gate, and sinter_audit_log caches."""
        counts: dict[str, int] = {}
        if self._alloy_dag is not None:
            counts["alloy_alias_dag"] = self._alloy_dag.invalidate_cache(new_config_hash)
        if self._chloride_gate is not None:
            counts["chloride_gate"] = self._chloride_gate.invalidate_cache(new_config_hash)
        if self._audit_log is not None:
            counts["sinter_audit_log"] = self._audit_log.invalidate_cache(new_config_hash)
        return counts

    def seed_if_empty(
        self,
        payload: dict[str, Any],
        edition_tag: str = "seed-2026Q4",
        author: str = "system-seed",
    ) -> DictionaryEdition:
        """Idempotently initialize version 1 if no dictionary edition exists yet."""
        config_hash = self.compute_config_hash(payload)
        payload_copy = json.loads(canonical_json(payload))
        now_utc = utc_now_iso()

        if self._vault.is_degraded:
            if self._mem_active_version == 0:
                ed = DictionaryEdition(
                    version=1,
                    edition_tag=edition_tag,
                    status="active",
                    config_hash=config_hash,
                    canary_pct=100,
                    author=author,
                    created_at_utc=now_utc,
                    payload=payload_copy,
                    parent_version=None,
                )
                self._mem_editions[1] = ed
                self._mem_active_version = 1
                self.broadcast_invalidation(config_hash)
            return self._mem_editions[self._mem_active_version]

        with self._vault.immediate_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM active_pointer WHERE slot = ?;", (self.SLOT_NAME,)
            ).fetchone()
            if ptr is not None:
                active_ver = int(ptr["active_version"])
                return self._load_edition_row(conn, active_ver)

            conn.execute(
                """
                INSERT INTO dict_editions(
                    version, edition_tag, status, config_hash, payload_json, canary_pct, author, created_at_utc, parent_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (1, edition_tag, "active", config_hash, canonical_json(payload_copy), 100, author, now_utc, None),
            )
            conn.execute(
                """
                INSERT INTO active_pointer(slot, active_version, config_hash, updated_at_utc)
                VALUES (?, ?, ?, ?);
                """,
                (self.SLOT_NAME, 1, config_hash, now_utc),
            )
        self.broadcast_invalidation(config_hash)
        return self.get_active_edition()

    @staticmethod
    def _load_edition_row(conn: sqlite3.Connection, version: int) -> DictionaryEdition:
        row = conn.execute(
            "SELECT * FROM dict_editions WHERE version = ?;", (version,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Dictionary edition version={version} not found")
        return DictionaryEdition(
            version=int(row["version"]),
            edition_tag=str(row["edition_tag"]),
            status=str(row["status"]),
            config_hash=str(row["config_hash"]),
            canary_pct=int(row["canary_pct"]),
            author=str(row["author"]),
            created_at_utc=str(row["created_at_utc"]),
            payload=json.loads(str(row["payload_json"])),
            parent_version=row["parent_version"],
        )

    def get_active_edition(self) -> DictionaryEdition:
        """Return currently active dictionary edition."""
        if self._vault.is_degraded:
            if self._mem_active_version not in self._mem_editions:
                raise KeyError("No dictionary edition initialized in degraded memory store")
            return self._mem_editions[self._mem_active_version]

        with self._vault.read_connection() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM active_pointer WHERE slot = ?;", (self.SLOT_NAME,)
            ).fetchone()
            if ptr is None:
                raise KeyError("No active dictionary edition pointer found")
            return self._load_edition_row(conn, int(ptr["active_version"]))

    def list_editions(self) -> list[DictionaryEdition]:
        """List all stored dictionary editions in ascending version order."""
        if self._vault.is_degraded:
            return [self._mem_editions[k] for k in sorted(self._mem_editions)]

        with self._vault.read_connection() as conn:
            rows = conn.execute("SELECT version FROM dict_editions ORDER BY version ASC;").fetchall()
            return [self._load_edition_row(conn, int(r["version"])) for r in rows]

    def publish_edition(self, req: PublishRequest) -> TransitionResult:
        """Publish a new full or canary edition guarded by expected_version optimistic lock."""
        if not (1 <= int(req.canary_pct) <= 100):
            raise ValueError("canary_pct must be within [1, 100]")

        payload_copy = json.loads(canonical_json(req.payload))
        new_hash = self.compute_config_hash(payload_copy)
        status_val = "canary" if req.canary_pct < 100 else "active"
        now_utc = utc_now_iso()

        if self._vault.is_degraded:
            if req.expected_version != self._mem_active_version:
                raise StaleVersionError(req.expected_version, self._mem_active_version)
            prev_ver = self._mem_active_version
            next_ver = (max(self._mem_editions) + 1) if self._mem_editions else 1
            ed = DictionaryEdition(
                version=next_ver,
                edition_tag=req.edition_tag,
                status=status_val,
                config_hash=new_hash,
                canary_pct=int(req.canary_pct),
                author=req.author,
                created_at_utc=now_utc,
                payload=payload_copy,
                parent_version=prev_ver if prev_ver > 0 else None,
            )
            self._mem_editions[next_ver] = ed
            self._mem_active_version = next_ver
            invalidated = self.broadcast_invalidation(new_hash)
            return TransitionResult(
                accepted=True,
                action="publish",
                active_version=next_ver,
                previous_version=prev_ver,
                config_hash=new_hash,
                invalidated_modules=invalidated,
                storage_mode=self._vault.status.storage_mode,
                message=f"Published edition v{next_ver} ({status_val}) in degraded memory store",
            )

        with self._vault.immediate_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM active_pointer WHERE slot = ?;", (self.SLOT_NAME,)
            ).fetchone()
            actual_ver = int(ptr["active_version"]) if ptr is not None else 0
            if req.expected_version != actual_ver:
                raise StaleVersionError(req.expected_version, actual_ver)

            max_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS mx FROM dict_editions;").fetchone()
            next_ver = int(max_row["mx"]) + 1
            if actual_ver > 0:
                conn.execute(
                    "UPDATE dict_editions SET status = 'archived' WHERE version = ?;",
                    (actual_ver,),
                )
            conn.execute(
                """
                INSERT INTO dict_editions(
                    version, edition_tag, status, config_hash, payload_json, canary_pct, author, created_at_utc, parent_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    next_ver,
                    req.edition_tag,
                    status_val,
                    new_hash,
                    canonical_json(payload_copy),
                    int(req.canary_pct),
                    req.author,
                    now_utc,
                    actual_ver if actual_ver > 0 else None,
                ),
            )
            conn.execute(
                """
                INSERT INTO active_pointer(slot, active_version, config_hash, updated_at_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(slot) DO UPDATE SET
                    active_version = excluded.active_version,
                    config_hash = excluded.config_hash,
                    updated_at_utc = excluded.updated_at_utc;
                """,
                (self.SLOT_NAME, next_ver, new_hash, now_utc),
            )

        invalidated = self.broadcast_invalidation(new_hash)
        return TransitionResult(
            accepted=True,
            action="publish",
            active_version=next_ver,
            previous_version=actual_ver,
            config_hash=new_hash,
            invalidated_modules=invalidated,
            storage_mode=self._vault.status.storage_mode,
            message=f"Published edition v{next_ver} ({status_val})",
        )

    def rollback_edition(
        self, expected_version: int, target_version: int, author: str = "operator"
    ) -> TransitionResult:
        """Roll back to target_version payload as a monotonic new edition with optimistic lock."""
        now_utc = utc_now_iso()

        if self._vault.is_degraded:
            if expected_version != self._mem_active_version:
                raise StaleVersionError(expected_version, self._mem_active_version)
            if target_version not in self._mem_editions:
                raise KeyError(f"Target version {target_version} does not exist")
            target = self._mem_editions[target_version]
            next_ver = max(self._mem_editions) + 1
            restored = DictionaryEdition(
                version=next_ver,
                edition_tag=f"rollback-to-v{target_version}",
                status="active",
                config_hash=target.config_hash,
                canary_pct=100,
                author=author,
                created_at_utc=now_utc,
                payload=json.loads(canonical_json(target.payload)),
                parent_version=expected_version,
            )
            self._mem_editions[next_ver] = restored
            self._mem_active_version = next_ver
            invalidated = self.broadcast_invalidation(target.config_hash)
            return TransitionResult(
                accepted=True,
                action="rollback",
                active_version=next_ver,
                previous_version=expected_version,
                config_hash=target.config_hash,
                invalidated_modules=invalidated,
                storage_mode=self._vault.status.storage_mode,
                message=f"Rolled back to v{target_version} payload as edition v{next_ver}",
            )

        with self._vault.immediate_transaction() as conn:
            ptr = conn.execute(
                "SELECT active_version FROM active_pointer WHERE slot = ?;", (self.SLOT_NAME,)
            ).fetchone()
            actual_ver = int(ptr["active_version"]) if ptr is not None else 0
            if expected_version != actual_ver:
                raise StaleVersionError(expected_version, actual_ver)

            target = self._load_edition_row(conn, target_version)
            max_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS mx FROM dict_editions;").fetchone()
            next_ver = int(max_row["mx"]) + 1
            conn.execute(
                "UPDATE dict_editions SET status = 'rolled_back' WHERE version = ?;",
                (actual_ver,),
            )
            conn.execute(
                """
                INSERT INTO dict_editions(
                    version, edition_tag, status, config_hash, payload_json, canary_pct, author, created_at_utc, parent_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    next_ver,
                    f"rollback-to-v{target_version}",
                    "active",
                    target.config_hash,
                    canonical_json(target.payload),
                    100,
                    author,
                    now_utc,
                    actual_ver,
                ),
            )
            conn.execute(
                """
                UPDATE active_pointer
                SET active_version = ?, config_hash = ?, updated_at_utc = ?
                WHERE slot = ?;
                """,
                (next_ver, target.config_hash, now_utc, self.SLOT_NAME),
            )

        invalidated = self.broadcast_invalidation(target.config_hash)
        return TransitionResult(
            accepted=True,
            action="rollback",
            active_version=next_ver,
            previous_version=actual_ver,
            config_hash=target.config_hash,
            invalidated_modules=invalidated,
            storage_mode=self._vault.status.storage_mode,
            message=f"Rolled back to v{target_version} payload as edition v{next_ver}",
        )

    def get_state(self) -> dict[str, Any]:
        """Return active edition metadata, vault status, and downstream cache states."""
        active = self.get_active_edition()
        return {
            "active_version": active.version,
            "edition_tag": active.edition_tag,
            "status": active.status,
            "config_hash": active.config_hash,
            "canary_pct": active.canary_pct,
            "vault": self._vault.status.to_dict(),
            "downstream_caches": {
                "alloy_alias_dag": self._alloy_dag.cache_status() if self._alloy_dag else None,
                "chloride_gate": self._chloride_gate.cache_status() if self._chloride_gate else None,
                "sinter_audit_log": self._audit_log.cache_status() if self._audit_log else None,
            },
        }
