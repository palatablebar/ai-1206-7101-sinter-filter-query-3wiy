"""SHA-256 hash-chained audit ledger with config_hash cache and atomic JSON export."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from pathlib import Path
from typing import Any, Sequence

from sinter_filter_query.sinter_audit_log.contracts import (
    AuditExportReceipt,
    AuditRecord,
    ChainVerification,
)
from sinter_filter_query.sinter_wal_vault import SinterWalVault, canonical_json, utc_now_iso

GENESIS_PREV_HASH = "0" * 64


class SinterAuditLogService:
    """Appends tamper-evident audit records, verifies hash chains, and exports atomically."""

    def __init__(self, vault: SinterWalVault | None = None) -> None:
        self._vault = vault
        self._memory_records: list[AuditRecord] = []
        self._summary_cache: dict[str, dict[str, Any]] = {}
        self._active_config_hash: str = ""
        self._invalidation_count: int = 0

    @staticmethod
    def compute_entry_hash(
        seq: int,
        event_id: str,
        event_type: str,
        config_hash: str,
        payload: dict[str, Any],
        prev_hash: str,
        created_at_utc: str,
    ) -> str:
        """Compute deterministic SHA-256 link digest over record fields and predecessor hash."""
        material = "|".join(
            [
                str(seq),
                event_id,
                event_type,
                config_hash,
                canonical_json(payload),
                prev_hash,
                created_at_utc,
            ]
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def append_event(
        self,
        event_type: str,
        config_hash: str,
        payload: dict[str, Any],
        event_id: str | None = None,
        created_at_utc: str | None = None,
    ) -> AuditRecord:
        """Append a hash-chained audit record into SQLite WAL or degraded memory fallback."""
        eid = event_id or f"evt-{uuid.uuid4().hex[:16]}"
        ts = created_at_utc or utc_now_iso()
        payload_copy = json.loads(canonical_json(payload))

        if self._vault is not None and not self._vault.is_degraded:
            try:
                with self._vault.immediate_transaction() as conn:
                    last_row = conn.execute(
                        "SELECT seq, entry_hash FROM audit_entries ORDER BY seq DESC LIMIT 1;"
                    ).fetchone()
                    next_seq = (int(last_row["seq"]) + 1) if last_row else 1
                    prev_hash = str(last_row["entry_hash"]) if last_row else GENESIS_PREV_HASH
                    entry_hash = self.compute_entry_hash(
                        seq=next_seq,
                        event_id=eid,
                        event_type=event_type,
                        config_hash=config_hash,
                        payload=payload_copy,
                        prev_hash=prev_hash,
                        created_at_utc=ts,
                    )
                    conn.execute(
                        """
                        INSERT INTO audit_entries(
                            seq, event_id, event_type, config_hash, payload_json, prev_hash, entry_hash, created_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            next_seq,
                            eid,
                            event_type,
                            config_hash,
                            canonical_json(payload_copy),
                            prev_hash,
                            entry_hash,
                            ts,
                        ),
                    )
                self._summary_cache.pop(config_hash, None)
                return AuditRecord(
                    seq=next_seq,
                    event_id=eid,
                    event_type=event_type,
                    config_hash=config_hash,
                    payload=payload_copy,
                    prev_hash=prev_hash,
                    entry_hash=entry_hash,
                    created_at_utc=ts,
                )
            except (OSError, sqlite3.Error):
                pass

        next_seq = (self._memory_records[-1].seq + 1) if self._memory_records else 1
        prev_hash = self._memory_records[-1].entry_hash if self._memory_records else GENESIS_PREV_HASH
        entry_hash = self.compute_entry_hash(
            seq=next_seq,
            event_id=eid,
            event_type=event_type,
            config_hash=config_hash,
            payload=payload_copy,
            prev_hash=prev_hash,
            created_at_utc=ts,
        )
        rec = AuditRecord(
            seq=next_seq,
            event_id=eid,
            event_type=event_type,
            config_hash=config_hash,
            payload=payload_copy,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            created_at_utc=ts,
        )
        self._memory_records.append(rec)
        self._summary_cache.pop(config_hash, None)
        return rec

    def list_records(self) -> list[AuditRecord]:
        """Return ordered audit records from SQLite WAL or degraded memory store."""
        if self._vault is not None and not self._vault.is_degraded:
            try:
                with self._vault.read_connection() as conn:
                    rows = conn.execute(
                        """
                        SELECT seq, event_id, event_type, config_hash, payload_json, prev_hash, entry_hash, created_at_utc
                        FROM audit_entries ORDER BY seq ASC;
                        """
                    ).fetchall()
                    return [
                        AuditRecord(
                            seq=int(r["seq"]),
                            event_id=str(r["event_id"]),
                            event_type=str(r["event_type"]),
                            config_hash=str(r["config_hash"]),
                            payload=json.loads(str(r["payload_json"])),
                            prev_hash=str(r["prev_hash"]),
                            entry_hash=str(r["entry_hash"]),
                            created_at_utc=str(r["created_at_utc"]),
                        )
                        for r in rows
                    ]
            except (OSError, sqlite3.Error):
                pass
        return list(self._memory_records)

    def verify_chain(self, records: Sequence[AuditRecord] | None = None) -> ChainVerification:
        """Verify every link in the SHA-256 hash chain from genesis to head."""
        items = list(self.list_records() if records is None else records)
        if not items:
            return ChainVerification(
                valid=True,
                total_records=0,
                broken_seq=None,
                expected_hash=None,
                actual_hash=None,
                reason="EMPTY_CHAIN",
            )

        expected_prev = GENESIS_PREV_HASH
        expected_seq = 1
        for rec in items:
            if rec.seq != expected_seq:
                return ChainVerification(
                    valid=False,
                    total_records=len(items),
                    broken_seq=rec.seq,
                    expected_hash=None,
                    actual_hash=rec.entry_hash,
                    reason=f"SEQUENCE_GAP_EXPECTED_{expected_seq}_GOT_{rec.seq}",
                )
            if rec.prev_hash != expected_prev:
                return ChainVerification(
                    valid=False,
                    total_records=len(items),
                    broken_seq=rec.seq,
                    expected_hash=expected_prev,
                    actual_hash=rec.prev_hash,
                    reason="PREV_HASH_MISMATCH",
                )
            recomputed = self.compute_entry_hash(
                seq=rec.seq,
                event_id=rec.event_id,
                event_type=rec.event_type,
                config_hash=rec.config_hash,
                payload=rec.payload,
                prev_hash=rec.prev_hash,
                created_at_utc=rec.created_at_utc,
            )
            if recomputed != rec.entry_hash:
                return ChainVerification(
                    valid=False,
                    total_records=len(items),
                    broken_seq=rec.seq,
                    expected_hash=recomputed,
                    actual_hash=rec.entry_hash,
                    reason="ENTRY_HASH_TAMPERED",
                )
            expected_prev = rec.entry_hash
            expected_seq += 1

        return ChainVerification(
            valid=True,
            total_records=len(items),
            broken_seq=None,
            expected_hash=expected_prev,
            actual_hash=expected_prev,
            reason="CHAIN_INTACT",
        )

    def get_summary(self, config_hash: str) -> tuple[dict[str, Any], bool]:
        """Return config_hash-cached audit summary and chain verification status."""
        if config_hash in self._summary_cache:
            return dict(self._summary_cache[config_hash]), True
        records = self.list_records()
        verification = self.verify_chain(records)
        filtered = [r for r in records if r.config_hash == config_hash]
        summary = {
            "config_hash": config_hash,
            "total_records": len(records),
            "config_records": len(filtered),
            "head_hash": records[-1].entry_hash if records else GENESIS_PREV_HASH,
            "verification": verification.to_dict(),
        }
        self._summary_cache[config_hash] = summary
        self._active_config_hash = config_hash
        return dict(summary), False

    def export_atomic_json(
        self, output_path: str | Path, config_hash: str | None = None
    ) -> AuditExportReceipt:
        """Atomically export audit chain to JSON using temp file + fsync + os.replace."""
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        records = self.list_records()
        verification = self.verify_chain(records)
        active_hash = config_hash or self._active_config_hash or (
            records[-1].config_hash if records else ""
        )
        _, cache_hit = self.get_summary(active_hash)
        payload = {
            "config_hash": active_hash,
            "verification": verification.to_dict(),
            "records": [r.to_dict() for r in records],
        }
        raw_bytes = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

        return AuditExportReceipt(
            export_path=str(target),
            config_hash=active_hash,
            record_count=len(records),
            chain_valid=verification.valid,
            bytes_written=len(raw_bytes),
            cache_hit=cache_hit,
        )

    def invalidate_cache(self, new_config_hash: str | None = None) -> int:
        """Invalidate cached audit summaries when active dictionary edition changes."""
        evicted = len(self._summary_cache)
        self._summary_cache.clear()
        if new_config_hash is not None:
            self._active_config_hash = new_config_hash
        self._invalidation_count += 1
        return evicted

    def cache_status(self) -> dict[str, Any]:
        return {
            "active_config_hash": self._active_config_hash,
            "cached_summaries": len(self._summary_cache),
            "invalidation_count": self._invalidation_count,
        }
