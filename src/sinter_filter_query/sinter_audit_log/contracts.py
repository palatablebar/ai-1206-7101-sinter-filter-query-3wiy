"""Data contracts for sinter_audit_log."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AuditRecord:
    """Single hash-chained audit entry bound to a dictionary config_hash."""

    seq: int
    event_id: str
    event_type: str
    config_hash: str
    payload: dict[str, Any]
    prev_hash: str
    entry_hash: str
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_id": self.event_id,
            "event_type": self.event_type,
            "config_hash": self.config_hash,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class ChainVerification:
    """Result of full SHA-256 hash-chain tamper detection."""

    valid: bool
    total_records: int
    broken_seq: int | None
    expected_hash: str | None
    actual_hash: str | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "total_records": self.total_records,
            "broken_seq": self.broken_seq,
            "expected_hash": self.expected_hash,
            "actual_hash": self.actual_hash,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AuditExportReceipt:
    """Receipt returned after atomic fsync + os.replace JSON audit export."""

    export_path: str
    config_hash: str
    record_count: int
    chain_valid: bool
    bytes_written: int
    cache_hit: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "export_path": self.export_path,
            "config_hash": self.config_hash,
            "record_count": self.record_count,
            "chain_valid": self.chain_valid,
            "bytes_written": self.bytes_written,
            "cache_hit": self.cache_hit,
        }
