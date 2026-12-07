"""Public parser facade preserving UTF-8 character and byte spans."""

from __future__ import annotations

from sieve_mesh_query.mesh_token_parse.contracts import (
    ParsedSieveQuery,
    TokenKind,
    TokenParseError,
)
from sieve_mesh_query.mesh_token_parse.offset_lexer import (
    fold_with_offset_map,
    scan_sieve_tokens,
)


class MeshTokenParserService:
    """Parses noisy industrial sieve queries while retaining exact raw offsets."""

    def parse(self, raw_query: str) -> ParsedSieveQuery:
        if not isinstance(raw_query, str):
            raise TokenParseError("INVALID_QUERY_TYPE", "raw_query must be a string")
        if not raw_query.strip():
            raise TokenParseError("EMPTY_SIEVE_QUERY", "raw_query cannot be blank")

        stream = fold_with_offset_map(raw_query)
        if not stream.folded_text.strip():
            raise TokenParseError("INVISIBLE_ONLY_QUERY", "raw_query contains only invisible characters")

        tokens = scan_sieve_tokens(raw_query, stream)
        mesh_counts = tuple(
            tok.numeric_value for tok in tokens
            if tok.kind == TokenKind.MESH_COUNT and tok.numeric_value is not None
        )
        apertures_um = tuple(
            tok.numeric_value for tok in tokens
            if tok.kind == TokenKind.APERTURE_UM and tok.numeric_value is not None
        )
        alloys = tuple(tok.canonical_text for tok in tokens if tok.kind == TokenKind.ALLOY_GRADE)
        weaves = tuple(tok.canonical_text for tok in tokens if tok.kind == TokenKind.WEAVE_PATTERN)

        domain_chars = sum(
            len(tok.canonical_text)
            for tok in tokens
            if tok.kind != TokenKind.NOISE_OR_OOD
        )
        total_chars = max(1, sum(len(tok.canonical_text) for tok in tokens))
        domain_ratio = domain_chars / total_chars

        diagnostics: list[str] = []
        if stream.zero_width_stripped > 0:
            diagnostics.append(f"STRIPPED_ZERO_WIDTH:{stream.zero_width_stripped}")
        if stream.fullwidth_folded > 0:
            diagnostics.append(f"FOLDED_FULLWIDTH_OR_SUBSCRIPT:{stream.fullwidth_folded}")
        if not mesh_counts and not apertures_um and not alloys and not weaves:
            diagnostics.append("NO_SIEVE_DOMAIN_SLOTS")

        return ParsedSieveQuery(
            raw_query=raw_query,
            normalized_query=" ".join(tok.canonical_text for tok in tokens),
            tokens=tuple(tokens),
            mesh_counts=mesh_counts,
            apertures_um=apertures_um,
            alloys=alloys,
            weaves=weaves,
            domain_token_ratio=domain_ratio,
            zero_width_stripped=stream.zero_width_stripped,
            fullwidth_folded=stream.fullwidth_folded,
            diagnostics=tuple(diagnostics),
        )

    def verify_roundtrip_offsets(self, parsed: ParsedSieveQuery) -> bool:
        """Verify every token slice matches both UTF-8 character and byte indexing."""
        raw_bytes = parsed.raw_query.encode("utf-8")
        for tok in parsed.tokens:
            if parsed.raw_query[tok.char_start:tok.char_end] != tok.raw_slice:
                return False
            if raw_bytes[tok.byte_start:tok.byte_end].decode("utf-8") != tok.raw_slice:
                return False
        return True
