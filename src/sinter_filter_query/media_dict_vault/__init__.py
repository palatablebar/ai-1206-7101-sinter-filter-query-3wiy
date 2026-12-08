"""Public facade for media_dict_vault."""

from __future__ import annotations

from sinter_filter_query.media_dict_vault.contracts import (
    DictionaryEdition,
    PublishRequest,
    StaleVersionError,
    TransitionResult,
    VaultDegradedError,
)
from sinter_filter_query.media_dict_vault.service import MediaDictVaultService

__all__ = [
    "DictionaryEdition",
    "MediaDictVaultService",
    "PublishRequest",
    "StaleVersionError",
    "TransitionResult",
    "VaultDegradedError",
]
