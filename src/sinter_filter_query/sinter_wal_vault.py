"""SQLite WAL vault primitive with BEGIN IMMEDIATE transaction support and degraded fallback."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    """Return current UTC timestamp in canonical ISO-8601 Z format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class VaultStatus:
    """Operational state of the SQLite WAL persistence vault."""

    db_path: str
    storage_mode: str
    wal_enabled: bool
    degraded_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "db_path": self.db_path,
            "storage_mode": self.storage_mode,
            "wal_enabled": self.wal_enabled,
            "degraded_reason": self.degraded_reason,
        }


class SinterWalVault:
    """Manages SQLite WAL connections, schema initialization, and immediate-lock transactions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._degraded_reason: str | None = None
        self._wal_enabled = False
        self._storage_mode = "sqlite_wal"
        self._init_storage()

    @property
    def is_degraded(self) -> bool:
        return self._storage_mode != "sqlite_wal"

    @property
    def status(self) -> VaultStatus:
        return VaultStatus(
            db_path=str(self.db_path),
            storage_mode=self._storage_mode,
            wal_enabled=self._wal_enabled,
            degraded_reason=self._degraded_reason,
        )

    def _init_storage(self) -> None:
        try:
            parent = self.db_path.parent
            if parent.exists() and not parent.is_dir():
                raise NotADirectoryError(f"Parent path is not a directory: {parent}")
            parent.mkdir(parents=True, exist_ok=True)
            if self.db_path.exists() and self.db_path.is_dir():
                raise IsADirectoryError(f"Database path is a directory: {self.db_path}")
            conn = self._open_connection()
            try:
                mode_row = conn.execute("PRAGMA journal_mode=WAL;").fetchone()
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA foreign_keys=ON;")
                self._wal_enabled = bool(mode_row and str(mode_row[0]).lower() == "wal")
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS dict_editions (
                        version INTEGER PRIMARY KEY,
                        edition_tag TEXT NOT NULL,
                        status TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        canary_pct INTEGER NOT NULL DEFAULT 100,
                        author TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL,
                        parent_version INTEGER
                    );

                    CREATE TABLE IF NOT EXISTS active_pointer (
                        slot TEXT PRIMARY KEY,
                        active_version INTEGER NOT NULL,
                        config_hash TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS audit_entries (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_id TEXT UNIQUE NOT NULL,
                        event_type TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        prev_hash TEXT NOT NULL,
                        entry_hash TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()
        except (OSError, sqlite3.Error) as exc:
            self._storage_mode = "degraded_memory"
            self._wal_enabled = False
            self._degraded_reason = f"{type(exc).__name__}: {exc}"

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire a SQLite BEGIN IMMEDIATE write lock and commit/rollback deterministically."""
        if self.is_degraded:
            raise OSError(self._degraded_reason or "Vault is in degraded memory mode")
        conn = self._open_connection()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Open a read-only style connection for snapshot queries."""
        if self.is_degraded:
            raise OSError(self._degraded_reason or "Vault is in degraded memory mode")
        conn = self._open_connection()
        try:
            yield conn
        finally:
            conn.close()

    def verify_integrity(self) -> dict[str, Any]:
        """Run SQLite PRAGMA quick_check and summarize stored counts."""
        if self.is_degraded:
            return {
                "ok": False,
                "storage_mode": self._storage_mode,
                "degraded_reason": self._degraded_reason,
                "edition_count": 0,
                "audit_count": 0,
            }
        try:
            with self.read_connection() as conn:
                qc = conn.execute("PRAGMA quick_check;").fetchone()
                ed_count = conn.execute("SELECT COUNT(*) FROM dict_editions;").fetchone()[0]
                au_count = conn.execute("SELECT COUNT(*) FROM audit_entries;").fetchone()[0]
                return {
                    "ok": bool(qc and qc[0] == "ok"),
                    "storage_mode": self._storage_mode,
                    "wal_enabled": self._wal_enabled,
                    "edition_count": int(ed_count),
                    "audit_count": int(au_count),
                }
        except (OSError, sqlite3.Error) as exc:
            return {
                "ok": False,
                "storage_mode": "degraded_memory",
                "degraded_reason": f"{type(exc).__name__}: {exc}",
                "edition_count": 0,
                "audit_count": 0,
            }


def canonical_json(obj: Any) -> str:
    """Serialize Python structures to canonical deterministic JSON."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
