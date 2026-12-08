"""Unit tests for mesh_query_lexer."""

from __future__ import annotations

import unittest

from sinter_filter_query.mesh_query_lexer import LexerConfig, MeshQueryLexerService


class TestMeshQueryLexer(unittest.TestCase):
    def setUp(self) -> None:
        self.lexer = MeshQueryLexerService()

    def test_bom_and_fullwidth_offset_roundtrip(self) -> None:
        raw = "\ufeff３００目钛棒 120℃"
        res = self.lexer.tokenize(raw)
        self.assertTrue(res.stripped_bom)
        self.assertTrue(self.lexer.verify_offset_roundtrip(res))
        mesh_tok = next(t for t in res.tokens if t.kind == "MESH_SPEC")
        self.assertEqual(mesh_tok.normalized, "300目")
        self.assertEqual(mesh_tok.span.raw_slice, "３００目")
        self.assertTrue(mesh_tok.had_fullwidth)
        char_slice, byte_slice = self.lexer.slice_raw_by_token(raw, mesh_tok)
        self.assertEqual(char_slice, "３００目")
        self.assertEqual(byte_slice.decode("utf-8"), "３００目")

    def test_zero_width_cf_inside_alloy_token_preserves_span(self) -> None:
        raw = "5\u00b5m 316\u200b\u200cL折波"
        res = self.lexer.tokenize(raw)
        self.assertEqual(len(res.stripped_cf_offsets), 2)
        self.assertTrue(self.lexer.verify_offset_roundtrip(res))
        alloy_tok = next(t for t in res.tokens if t.kind == "ALLOY_TERM")
        self.assertEqual(alloy_tok.normalized, "316l")
        self.assertEqual(alloy_tok.stripped_cf_count, 2)
        self.assertEqual(alloy_tok.span.raw_slice, "316\u200b\u200cL")
        raw_bytes = raw.encode("utf-8")
        self.assertEqual(
            raw_bytes[alloy_tok.span.raw_byte_start : alloy_tok.span.raw_byte_end].decode("utf-8"),
            "316\u200b\u200cL",
        )

    def test_combining_marks_and_four_byte_emoji_utf8_offsets(self) -> None:
        raw = "🔥 e\u0301tanol 40微米 哈氏合金C276"
        res = self.lexer.tokenize(raw)
        self.assertTrue(self.lexer.verify_offset_roundtrip(res))
        comb_tok = next(t for t in res.tokens if "tanol" in t.normalized)
        self.assertTrue(comb_tok.had_combining)
        self.assertEqual(comb_tok.normalized, "étanol")
        self.assertEqual(comb_tok.span.raw_slice, "e\u0301tanol")
        self.assertEqual(comb_tok.span.raw_byte_start - comb_tok.span.raw_char_start, 3)

    def test_micro_sign_and_celsius_nfkc_expansion(self) -> None:
        raw = "0.5\u00b5m 95℃ pH1.5"
        res = self.lexer.tokenize(raw)
        self.assertTrue(self.lexer.verify_offset_roundtrip(res))
        micron_tok = next(t for t in res.tokens if t.kind == "MICRON_SPEC")
        self.assertEqual(micron_tok.normalized, "0.5μm")
        self.assertEqual(micron_tok.span.raw_slice, "0.5\u00b5m")
        temp_tok = next(t for t in res.tokens if "°c" in t.normalized)
        self.assertEqual(temp_tok.span.raw_slice, "95℃")

    def test_disable_nfkc_and_case_folding_config(self) -> None:
        custom = MeshQueryLexerService(LexerConfig(apply_nfkc=False, fold_ascii_case=False))
        raw = "316L 100MESH"
        res = custom.tokenize(raw)
        self.assertIn("316L", [t.normalized for t in res.tokens])
        self.assertIn("100MESH", [t.normalized for t in res.tokens])
        self.assertTrue(custom.verify_offset_roundtrip(res))

    def test_empty_or_whitespace_only_and_type_guard(self) -> None:
        res = self.lexer.tokenize("\ufeff \u200b \t ")
        self.assertTrue(res.stripped_bom)
        self.assertEqual(res.tokens, ())
        self.assertTrue(self.lexer.verify_offset_roundtrip(res))
        with self.assertRaises(TypeError):
            self.lexer.tokenize(123)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
