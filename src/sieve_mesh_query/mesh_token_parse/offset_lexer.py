"""Offset-preserving Unicode folder and regex scanner for powder sieve queries."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from sieve_mesh_query.mesh_token_parse.contracts import SieveToken, TokenKind

ZERO_WIDTH_CHARS = frozenset({"\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"})

SUBSCRIPT_SUPERSCRIPT_MAP = str.maketrans({
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "µ": "u", "μ": "u", "Ｍ": "M", "ｍ": "m",
})

ALLOY_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])("
    r"SUS\s*316L|SUS\s*316|SUS\s*304|022Cr17Ni12Mo2|06Cr19Ni10|"
    r"DUPLEX\s*2205|2205双相钢|HASTELLOY[\s\-_]*C276|HC[\s\-_]*276|"
    r"TITANIUM[\s\-_]*GR2|TA2|Q235|316L|316|304"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)
MESH_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(目|mesh)", re.IGNORECASE)
APERTURE_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(um|微米|micron)", re.IGNORECASE)
WEAVE_PATTERN = re.compile(
    r"(五层烧结网|斜纹密纹|平纹席型|斜纹编织|平纹编织|方孔平纹|高目席型|"
    r"烧结网|席型网|密纹|斜纹|斜织|平纹|平织|"
    r"plain_weave|twill_weave|dutch_plain|dutch_twill|sintered_5layer)",
    re.IGNORECASE,
)
MEDIUM_PATTERN = re.compile(
    r"(碳酸锂|盐酸酸洗|盐酸|氯离子盐雾|氯离子|氯化钠|磷酸|强酸|高氯|碱液|硫酸|干粉|"
    r"hydrochloric_acid|chloride_brine|hot_lithium_carbonate|inert_powder)",
    re.IGNORECASE,
)
WHITESPACE_OR_EMOJI_SPLIT = re.compile(r"[^\s,;，；、|]+")


@dataclass(frozen=True)
class FoldedStream:
    """Normalized character stream keeping 1-to-N original char span mapping."""

    folded_text: str
    char_orig_start: tuple[int, ...]
    char_orig_end: tuple[int, ...]
    byte_offsets: tuple[int, ...]
    zero_width_stripped: int
    fullwidth_folded: int


def build_byte_offsets(raw_query: str) -> tuple[int, ...]:
    """Compute cumulative UTF-8 byte offsets for every character boundary in raw_query."""
    offsets = [0]
    running = 0
    for ch in raw_query:
        running += len(ch.encode("utf-8"))
        offsets.append(running)
    return tuple(offsets)


def fold_with_offset_map(raw_query: str) -> FoldedStream:
    """Apply NFKC/subscript/zero-width normalization while preserving exact character spans."""
    byte_offsets = build_byte_offsets(raw_query)
    folded_chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    zw_count = 0
    fw_count = 0

    for idx, ch in enumerate(raw_query):
        if ch in ZERO_WIDTH_CHARS or unicodedata.category(ch) == "Cf":
            zw_count += 1
            continue
        if unicodedata.combining(ch):
            if ends:
                ends[-1] = idx + 1
            continue
        mapped = ch.translate(SUBSCRIPT_SUPERSCRIPT_MAP)
        nfkc = unicodedata.normalize("NFKC", mapped)
        if nfkc != ch:
            fw_count += 1
        for piece in nfkc:
            folded_chars.append(piece)
            starts.append(idx)
            ends.append(idx + 1)

    return FoldedStream(
        folded_text="".join(folded_chars),
        char_orig_start=tuple(starts),
        char_orig_end=tuple(ends),
        byte_offsets=byte_offsets,
        zero_width_stripped=zw_count,
        fullwidth_folded=fw_count,
    )


def _canonical_alloy(raw_match: str) -> str:
    compact = re.sub(r"[\s\-_]+", "", raw_match).upper()
    mapping = {
        "316L": "316L",
        "SUS316L": "SUS316L",
        "316": "SUS316",
        "SUS316": "SUS316",
        "304": "304",
        "SUS304": "SUS304",
        "022CR17NI12MO2": "022Cr17Ni12Mo2",
        "06CR19NI10": "06Cr19Ni10",
        "DUPLEX2205": "DUPLEX2205",
        "2205双相钢": "DUPLEX2205",
        "HASTELLOYC276": "HASTELLOY_C276",
        "HC276": "HC276",
        "TITANIUMGR2": "TITANIUM_GR2",
        "TA2": "TITANIUM_GR2",
        "Q235": "Q235",
    }
    return mapping.get(compact, compact)


def _canonical_weave(raw_match: str) -> str:
    key = raw_match.strip().lower()
    mapping = {
        "平纹": "平纹编织",
        "平织": "平纹编织",
        "方孔平纹": "平纹编织",
        "平纹编织": "平纹编织",
        "plain_weave": "plain_weave",
        "斜纹": "斜纹编织",
        "斜织": "斜纹编织",
        "斜纹编织": "斜纹编织",
        "twill_weave": "twill_weave",
        "密纹": "dutch_plain",
        "席型网": "dutch_plain",
        "平纹席型": "dutch_plain",
        "dutch_plain": "dutch_plain",
        "斜纹密纹": "dutch_twill",
        "高目席型": "dutch_twill",
        "dutch_twill": "dutch_twill",
        "烧结网": "烧结网",
        "五层烧结网": "sintered_5layer",
        "sintered_5layer": "sintered_5layer",
    }
    return mapping.get(key, raw_match.strip())


def scan_sieve_tokens(raw_query: str, stream: FoldedStream) -> list[SieveToken]:
    """Scan domain slots and fallback tokens while preventing span overlap."""
    text = stream.folded_text
    if not text:
        return []

    occupied = [False] * len(text)
    collected: list[tuple[int, int, SieveToken]] = []

    def try_claim(f_start: int, f_end: int, kind: TokenKind, canonical: str, num_val: float | None, unit: str | None) -> None:
        if f_start >= f_end or any(occupied[f_start:f_end]):
            return
        for pos in range(f_start, f_end):
            occupied[pos] = True
        orig_c_start = stream.char_orig_start[f_start]
        orig_c_end = stream.char_orig_end[f_end - 1]
        b_start = stream.byte_offsets[orig_c_start]
        b_end = stream.byte_offsets[orig_c_end]
        collected.append(
            (
                orig_c_start,
                orig_c_end,
                SieveToken(
                    kind=kind,
                    canonical_text=canonical,
                    raw_slice=raw_query[orig_c_start:orig_c_end],
                    char_start=orig_c_start,
                    char_end=orig_c_end,
                    byte_start=b_start,
                    byte_end=b_end,
                    numeric_value=num_val,
                    unit=unit,
                ),
            )
        )

    for match in MESH_PATTERN.finditer(text):
        val = float(match.group(1))
        try_claim(match.start(), match.end(), TokenKind.MESH_COUNT, f"{val:g}目", val, "mesh")

    for match in APERTURE_PATTERN.finditer(text):
        val = float(match.group(1))
        try_claim(match.start(), match.end(), TokenKind.APERTURE_UM, f"{val:g}um", val, "um")

    for match in ALLOY_PATTERN.finditer(text):
        canon = _canonical_alloy(match.group(1))
        try_claim(match.start(), match.end(), TokenKind.ALLOY_GRADE, canon, None, None)

    for match in WEAVE_PATTERN.finditer(text):
        canon = _canonical_weave(match.group(1))
        try_claim(match.start(), match.end(), TokenKind.WEAVE_PATTERN, canon, None, None)

    for match in MEDIUM_PATTERN.finditer(text):
        try_claim(match.start(), match.end(), TokenKind.MEDIUM_TERM, match.group(1).strip(), None, None)

    idx = 0
    while idx < len(text):
        if occupied[idx] or text[idx].isspace() or text[idx] in ",;，；、|":
            idx += 1
            continue
        end = idx + 1
        while end < len(text) and not occupied[end] and not text[end].isspace() and text[end] not in ",;，；、|":
            end += 1
        chunk = text[idx:end].strip()
        if chunk:
            try_claim(idx, end, TokenKind.NOISE_OR_OOD, chunk, None, None)
        idx = end

    collected.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in collected]
