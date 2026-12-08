"""Data contracts for mesh_query_lexer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LexerConfig:
    """Configuration flags controlling unicode normalization and control stripping."""

    strip_bom: bool = True
    strip_cf: bool = True
    apply_nfkc: bool = True
    fold_ascii_case: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "strip_bom": self.strip_bom,
            "strip_cf": self.strip_cf,
            "apply_nfkc": self.apply_nfkc,
            "fold_ascii_case": self.fold_ascii_case,
        }


@dataclass(frozen=True)
class SpanMapping:
    """Exact character and UTF-8 byte offsets back to the uncleaned raw input string."""

    raw_char_start: int
    raw_char_end: int
    raw_byte_start: int
    raw_byte_end: int
    raw_slice: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_char_start": self.raw_char_start,
            "raw_char_end": self.raw_char_end,
            "raw_byte_start": self.raw_byte_start,
            "raw_byte_end": self.raw_byte_end,
            "raw_slice": self.raw_slice,
        }


@dataclass(frozen=True)
class LexToken:
    """Normalized query token retaining exact origin offsets in raw text."""

    token_id: int
    normalized: str
    kind: str
    span: SpanMapping
    had_fullwidth: bool
    had_combining: bool
    stripped_cf_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "token_id": self.token_id,
            "normalized": self.normalized,
            "kind": self.kind,
            "span": self.span.to_dict(),
            "had_fullwidth": self.had_fullwidth,
            "had_combining": self.had_combining,
            "stripped_cf_count": self.stripped_cf_count,
        }


@dataclass(frozen=True)
class LexResult:
    """Complete lexing output with cleaned text, token offsets, and stripped markers."""

    raw_text: str
    cleaned_text: str
    tokens: tuple[LexToken, ...]
    stripped_bom: bool
    stripped_cf_offsets: tuple[int, ...]
    total_utf8_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "cleaned_text": self.cleaned_text,
            "tokens": [t.to_dict() for t in self.tokens],
            "stripped_bom": self.stripped_bom,
            "stripped_cf_offsets": list(self.stripped_cf_offsets),
            "total_utf8_bytes": self.total_utf8_bytes,
        }
