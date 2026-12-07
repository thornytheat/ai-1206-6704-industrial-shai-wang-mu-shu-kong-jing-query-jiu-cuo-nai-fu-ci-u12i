"""Unit tests for UTF-8 char/byte offset-preserving sieve query tokenization."""

from __future__ import annotations

import unittest

from sieve_mesh_query.mesh_token_parse import (
    MeshTokenParserService,
    TokenKind,
    TokenParseError,
)


class TestMeshTokenParse(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = MeshTokenParserService()

    def test_fullwidth_subscript_and_zero_width_offsets(self) -> None:
        raw = "　２００目\u200b ＳＵＳ₃₁₆L　斜纹编织"
        parsed = self.parser.parse(raw)
        self.assertTrue(self.parser.verify_roundtrip_offsets(parsed))
        self.assertEqual(parsed.mesh_counts, (200.0,))
        self.assertEqual(parsed.alloys, ("SUS316L",))
        self.assertEqual(parsed.weaves, ("斜纹编织",))
        self.assertGreaterEqual(parsed.zero_width_stripped, 1)
        self.assertGreaterEqual(parsed.fullwidth_folded, 1)

    def test_emoji_and_multibyte_utf8_byte_offsets(self) -> None:
        raw = "🧪200目 SUS316L ７５μｍ"
        raw_bytes = raw.encode("utf-8")
        parsed = self.parser.parse(raw)
        self.assertTrue(self.parser.verify_roundtrip_offsets(parsed))
        mesh_tok = next(t for t in parsed.tokens if t.kind == TokenKind.MESH_COUNT)
        self.assertEqual(mesh_tok.char_start, 1)
        self.assertEqual(mesh_tok.byte_start, len("🧪".encode("utf-8")))
        self.assertEqual(raw_bytes[mesh_tok.byte_start:mesh_tok.byte_end].decode("utf-8"), "200目")
        ap_tok = next(t for t in parsed.tokens if t.kind == TokenKind.APERTURE_UM)
        self.assertEqual(ap_tok.canonical_text, "75um")
        self.assertEqual(raw[ap_tok.char_start:ap_tok.char_end], "７５μｍ")

    def test_zero_width_inside_numeric_token_preserves_outer_span(self) -> None:
        raw = "20\u200b0目 平纹编织"
        parsed = self.parser.parse(raw)
        self.assertTrue(self.parser.verify_roundtrip_offsets(parsed))
        self.assertEqual(parsed.mesh_counts, (200.0,))
        mesh_tok = next(t for t in parsed.tokens if t.kind == TokenKind.MESH_COUNT)
        self.assertEqual(mesh_tok.raw_slice, "20\u200b0目")
        self.assertEqual(mesh_tok.canonical_text, "200目")

    def test_combining_diacritic_stays_inside_token_span(self) -> None:
        raw = "200目 e\u0301 75μm"
        parsed = self.parser.parse(raw)
        self.assertTrue(self.parser.verify_roundtrip_offsets(parsed))
        self.assertEqual(parsed.mesh_counts, (200.0,))
        self.assertEqual(parsed.apertures_um, (75.0,))

    def test_non_sieve_query_has_zero_domain_ratio(self) -> None:
        raw = "办公室A4打印纸80g红色文件夹"
        parsed = self.parser.parse(raw)
        self.assertEqual(parsed.domain_token_ratio, 0.0)
        self.assertIn("NO_SIEVE_DOMAIN_SLOTS", parsed.diagnostics)
        self.assertTrue(all(tok.kind == TokenKind.NOISE_OR_OOD for tok in parsed.tokens))

    def test_blank_and_invisible_only_queries_raise_error(self) -> None:
        with self.assertRaises(TokenParseError) as ctx_empty:
            self.parser.parse("   \t\n ")
        self.assertEqual(ctx_empty.exception.code, "EMPTY_SIEVE_QUERY")

        with self.assertRaises(TokenParseError) as ctx_inv:
            self.parser.parse("\u200b\ufeff\u200d")
        self.assertEqual(ctx_inv.exception.code, "INVISIBLE_ONLY_QUERY")


if __name__ == "__main__":
    unittest.main()
