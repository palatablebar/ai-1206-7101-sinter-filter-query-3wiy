"""Unicode-safe industrial query lexer preserving exact char and UTF-8 byte offsets."""

from __future__ import annotations

import re
import unicodedata

from sinter_filter_query.mesh_query_lexer.contracts import (
    LexResult,
    LexToken,
    LexerConfig,
    SpanMapping,
)

_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "MICRON_SPEC",
        re.compile(r"\d+(?:\.\d+)?\s*(?:μm|um|微米|micron)", re.IGNORECASE),
    ),
    (
        "MESH_SPEC",
        re.compile(r"#?\d+(?:\.\d+)?\s*(?:目|mesh)", re.IGNORECASE),
    ),
    (
        "CONDITION_SPEC",
        re.compile(
            r"(?:\d+(?:\.\d+)?\s*(?:ppm|mg/l|°c|c(?=\s|$)|%|mpa|kpa|bar)|"
            r"ph\s*\d+(?:\.\d+)?|cl-)",
            re.IGNORECASE,
        ),
    ),
    (
        "ALLOY_TERM",
        re.compile(
            r"(?:hastelloy[-\s]?c276|monel[-\s]?400|inconel[-\s]?625|ti[-\s]?gr2|"
            r"ss\s?316l|ss\s?304l?|316l|304l?|c-?276|hc276|ta[12]|m400|"
            r"哈氏合金|哈氏c276|蒙乃尔|纯钛烧结滤芯|烧结钛|钛粉滤芯|钛棒|不锈钢316l|不锈钢304|316不锈钢)",
            re.IGNORECASE,
        ),
    ),
    (
        "FORM_TERM",
        re.compile(r"(?:折波|烧结网|粉末烧结|纤维毡|烧结滤芯|滤芯|钛棒|sintered|pleated)"),
    ),
    (
        "WORD",
        re.compile(r"[a-z\u00c0-\u024f0-9_.\-+]+|[\u4e00-\u9fff]+", re.IGNORECASE),
    ),
)


class MeshQueryLexerService:
    """Cleans mixed-width industrial filter queries while preserving exact origin spans."""

    def __init__(self, config: LexerConfig | None = None) -> None:
        self.config = config or LexerConfig()

    @staticmethod
    def _compute_utf8_prefix_offsets(raw_text: str) -> list[int]:
        offsets = [0]
        running = 0
        for ch in raw_text:
            running += len(ch.encode("utf-8"))
            offsets.append(running)
        return offsets

    @staticmethod
    def _is_fullwidth_or_compat(ch: str) -> bool:
        ea = unicodedata.east_asian_width(ch)
        if ea in {"F", "W"} and ord(ch) >= 0xFF01:
            return True
        return unicodedata.normalize("NFKC", ch) != ch

    def _align_clean_characters(
        self, raw_text: str
    ) -> tuple[str, list[tuple[int, int]], bool, list[int], list[bool], list[bool]]:
        """Map every cleaned character index back to its [raw_start, raw_end) span."""
        cleaned_chars: list[str] = []
        char_origins: list[tuple[int, int]] = []
        char_fullwidth: list[bool] = []
        char_combining: list[bool] = []
        stripped_cf_offsets: list[int] = []
        stripped_bom = False

        n = len(raw_text)
        idx = 0
        while idx < n:
            ch = raw_text[idx]
            if idx == 0 and ch == "\ufeff" and self.config.strip_bom:
                stripped_bom = True
                idx += 1
                continue
            if unicodedata.category(ch) == "Cf" and self.config.strip_cf:
                stripped_cf_offsets.append(idx)
                idx += 1
                continue

            cluster_start = idx
            cluster_end = idx + 1
            has_combining = unicodedata.combining(ch) != 0
            while cluster_end < n:
                nxt = raw_text[cluster_end]
                if unicodedata.category(nxt) == "Cf" and self.config.strip_cf:
                    stripped_cf_offsets.append(cluster_end)
                    cluster_end += 1
                    continue
                if unicodedata.combining(nxt) != 0:
                    has_combining = True
                    cluster_end += 1
                    continue
                break

            raw_cluster_chars = [
                raw_text[k]
                for k in range(cluster_start, cluster_end)
                if not (unicodedata.category(raw_text[k]) == "Cf" and self.config.strip_cf)
            ]
            cluster_str = "".join(raw_cluster_chars)
            had_fw = any(self._is_fullwidth_or_compat(c) for c in raw_cluster_chars)

            if self.config.apply_nfkc:
                norm_cluster = unicodedata.normalize("NFKC", cluster_str).replace("\u00b5", "\u03bc")
            else:
                norm_cluster = cluster_str

            if self.config.fold_ascii_case:
                norm_cluster = "".join(
                    c.lower() if ("A" <= c <= "Z") else c for c in norm_cluster
                )

            for out_ch in norm_cluster:
                cleaned_chars.append(out_ch)
                char_origins.append((cluster_start, cluster_end))
                char_fullwidth.append(had_fw)
                char_combining.append(has_combining)

            idx = cluster_end

        return (
            "".join(cleaned_chars),
            char_origins,
            stripped_bom,
            stripped_cf_offsets,
            char_fullwidth,
            char_combining,
        )

    def _find_token_ranges(self, cleaned_text: str) -> list[tuple[int, int, str]]:
        """Segment cleaned_text into non-overlapping domain tokens while preserving symbols."""
        matches: list[tuple[int, int, str]] = []
        occupied = [False] * len(cleaned_text)

        for kind, pattern in _TOKEN_PATTERNS:
            for m in pattern.finditer(cleaned_text):
                s, e = m.span()
                if s == e:
                    continue
                if any(occupied[i] for i in range(s, e)):
                    continue
                for i in range(s, e):
                    occupied[i] = True
                matches.append((s, e, kind))

        i = 0
        while i < len(cleaned_text):
            if occupied[i] or cleaned_text[i].isspace():
                i += 1
                continue
            j = i + 1
            while j < len(cleaned_text) and not occupied[j] and not cleaned_text[j].isspace():
                j += 1
            matches.append((i, j, "NOISE_SYMBOL"))
            i = j

        matches.sort(key=lambda item: item[0])
        return matches

    def tokenize(self, raw_text: str) -> LexResult:
        """Clean raw query text and emit tokens with exact char and UTF-8 byte spans."""
        if not isinstance(raw_text, str):
            raise TypeError("raw_text must be a str")

        utf8_offsets = self._compute_utf8_prefix_offsets(raw_text)
        (
            cleaned_text,
            char_origins,
            stripped_bom,
            stripped_cf_offsets,
            char_fullwidth,
            char_combining,
        ) = self._align_clean_characters(raw_text)

        cf_set = set(stripped_cf_offsets)
        ranges = self._find_token_ranges(cleaned_text)
        tokens: list[LexToken] = []

        for tok_id, (cs, ce, kind) in enumerate(ranges):
            raw_char_start = min(char_origins[k][0] for k in range(cs, ce))
            raw_char_end = max(char_origins[k][1] for k in range(cs, ce))
            raw_byte_start = utf8_offsets[raw_char_start]
            raw_byte_end = utf8_offsets[raw_char_end]
            raw_slice = raw_text[raw_char_start:raw_char_end]

            cf_inside = sum(1 for pos in cf_set if raw_char_start <= pos < raw_char_end)
            had_fw = any(char_fullwidth[k] for k in range(cs, ce))
            had_comb = any(char_combining[k] for k in range(cs, ce))

            norm_val = re.sub(r"\s+", " ", cleaned_text[cs:ce]).strip()
            tokens.append(
                LexToken(
                    token_id=tok_id,
                    normalized=norm_val,
                    kind=kind,
                    span=SpanMapping(
                        raw_char_start=raw_char_start,
                        raw_char_end=raw_char_end,
                        raw_byte_start=raw_byte_start,
                        raw_byte_end=raw_byte_end,
                        raw_slice=raw_slice,
                    ),
                    had_fullwidth=had_fw,
                    had_combining=had_comb,
                    stripped_cf_count=cf_inside,
                )
            )

        return LexResult(
            raw_text=raw_text,
            cleaned_text=cleaned_text,
            tokens=tuple(tokens),
            stripped_bom=stripped_bom,
            stripped_cf_offsets=tuple(stripped_cf_offsets),
            total_utf8_bytes=utf8_offsets[-1],
        )

    @staticmethod
    def slice_raw_by_token(raw_text: str, token: LexToken) -> tuple[str, bytes]:
        """Extract both raw Python str slice and raw UTF-8 byte slice using token offsets."""
        raw_bytes = raw_text.encode("utf-8")
        char_slice = raw_text[token.span.raw_char_start : token.span.raw_char_end]
        byte_slice = raw_bytes[token.span.raw_byte_start : token.span.raw_byte_end]
        return char_slice, byte_slice

    @classmethod
    def verify_offset_roundtrip(cls, lex_result: LexResult) -> bool:
        """Verify every token's char and UTF-8 byte offsets reconstruct raw_slice identically."""
        raw_bytes = lex_result.raw_text.encode("utf-8")
        for token in lex_result.tokens:
            cs, ce = token.span.raw_char_start, token.span.raw_char_end
            bs, be = token.span.raw_byte_start, token.span.raw_byte_end
            if not (0 <= cs <= ce <= len(lex_result.raw_text)):
                return False
            if not (0 <= bs <= be <= len(raw_bytes)):
                return False
            char_slice = lex_result.raw_text[cs:ce]
            try:
                byte_decoded = raw_bytes[bs:be].decode("utf-8")
            except UnicodeDecodeError:
                return False
            if char_slice != token.span.raw_slice or byte_decoded != token.span.raw_slice:
                return False
        return True
