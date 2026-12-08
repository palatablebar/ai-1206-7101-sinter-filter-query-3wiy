"""Data contracts for media_dict_vault."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class StaleVersionError(ValueError):
    """Raised when an optimistic-lock edition mutation fails expected_version check."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.error_code = "STALE_VERSION_CONFLICT"
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Stale version conflict: expected active_version={expected_version}, actual={actual_version}"
        )


class VaultDegradedError(RuntimeError):
    """Raised when strict persistence is requested on a degraded vault."""

    def __init__(self, reason: str) -> None:
        self.error_code = "VAULT_STORAGE_DEGRADED"
        super().__init__(reason)


@dataclass(frozen=True)
class DictionaryEdition:
    """Versioned snapshot of sintered media dictionary and alloy synonym edges."""

    version: int
    edition_tag: str
    status: str
    config_hash: str
    canary_pct: int
    author: str
    created_at_utc: str
    payload: dict[str, Any]
    parent_version: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "edition_tag": self.edition_tag,
            "status": self.status,
            "config_hash": self.config_hash,
            "canary_pct": self.canary_pct,
            "author": self.author,
            "created_at_utc": self.created_at_utc,
            "parent_version": self.parent_version,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class PublishRequest:
    """Optimistic-lock dictionary publish or canary release request."""

    expected_version: int
    edition_tag: str
    payload: dict[str, Any]
    author: str = "operator"
    canary_pct: int = 100


@dataclass(frozen=True)
class TransitionResult:
    """Result of an atomic edition publish, canary promotion, or rollback."""

    accepted: bool
    action: str
    active_version: int
    previous_version: int
    config_hash: str
    invalidated_modules: dict[str, int]
    storage_mode: str
    error_code: str | None = None
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "action": self.action,
            "active_version": self.active_version,
            "previous_version": self.previous_version,
            "config_hash": self.config_hash,
            "invalidated_modules": dict(self.invalidated_modules),
            "storage_mode": self.storage_mode,
            "error_code": self.error_code,
            "message": self.message,
        }
