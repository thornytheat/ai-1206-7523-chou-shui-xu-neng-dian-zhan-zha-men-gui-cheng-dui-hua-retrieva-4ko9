"""Service implementation for dirty utterance normalization, UTF-8 byte offset alignment, and coreference rewrite."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from .contracts import (
    ANAPHORIC_MARKERS,
    GATE_PATTERNS,
    HOIST_PATTERNS,
    UNIT_PATTERNS,
    ZONE_PATTERNS,
    ZERO_WIDTH_CODEPOINTS,
    DialogTurn,
    EntityAnchors,
    LexedQuery,
    TokenOffsetSpan,
)


TOKEN_REGEX = re.compile(r"[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*|[\u4e00-\u9fff]+")


def _is_emoji_or_noise(ch: str) -> bool:
    if ch in ZERO_WIDTH_CODEPOINTS:
        return True
    cp = ord(ch)
    if cp in {0xFE0E, 0xFE0F, 0x20E3}:
        return True
    if 0x1F300 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or 0x2300 <= cp <= 0x23FF:
        return True
    cat = unicodedata.category(ch)
    if cat in {"Cf", "Cc", "Cs", "Co"} and ch not in {"\t", "\n", "\r"}:
        return True
    return False


class HoistDialogLexerService:
    """Cleans operator follow-ups while keeping exact raw char and UTF-8 byte spans."""

    def normalize_with_alignment(
        self, raw_text: str
    ) -> tuple[str, list[tuple[int, int]], list[int], int]:
        """Return (cleaned_text, clean_to_raw_char_bounds, raw_char_to_byte_offset, stripped_count)."""
        if not isinstance(raw_text, str):
            raise TypeError("raw_text must be a string")

        raw_byte_offsets: list[int] = [0] * (len(raw_text) + 1)
        cumulative_bytes = 0
        for idx, ch in enumerate(raw_text):
            raw_byte_offsets[idx] = cumulative_bytes
            cumulative_bytes += len(ch.encode("utf-8"))
        raw_byte_offsets[len(raw_text)] = cumulative_bytes

        cleaned_chars: list[str] = []
        char_bounds: list[tuple[int, int]] = []
        stripped_count = 0

        for raw_idx, ch in enumerate(raw_text):
            if _is_emoji_or_noise(ch):
                stripped_count += 1
                continue
            if ch in {"\t", "\n", "\r"}:
                ch_norm = " "
            else:
                ch_norm = unicodedata.normalize("NFKC", ch)
            if not ch_norm:
                stripped_count += 1
                continue
            # Collapse consecutive spaces introduced by noisy separators while preserving span bounds
            for sub_ch in ch_norm:
                if unicodedata.category(sub_ch) == "Mn":
                    # Combining mark attached to previous character: extend prior bound if present
                    if char_bounds:
                        prev_start, _ = char_bounds[-1]
                        char_bounds[-1] = (prev_start, raw_idx + 1)
                    stripped_count += 1
                    continue
                if sub_ch == " " and cleaned_chars and cleaned_chars[-1] == " ":
                    stripped_count += 1
                    continue
                cleaned_chars.append(sub_ch)
                char_bounds.append((raw_idx, raw_idx + 1))

        cleaned_text = "".join(cleaned_chars)
        leading_trim = len(cleaned_text) - len(cleaned_text.lstrip(" "))
        trailing_trim = len(cleaned_text) - len(cleaned_text.rstrip(" "))
        if leading_trim > 0:
            cleaned_text = cleaned_text[leading_trim:]
            char_bounds = char_bounds[leading_trim:]
            stripped_count += leading_trim
        if trailing_trim > 0 and len(char_bounds) >= trailing_trim:
            cleaned_text = cleaned_text[: len(cleaned_text) - trailing_trim]
            char_bounds = char_bounds[: len(char_bounds) - trailing_trim]
            stripped_count += trailing_trim

        return cleaned_text, char_bounds, raw_byte_offsets, stripped_count

    def tokenize_with_spans(
        self,
        raw_text: str,
        cleaned_text: str,
        char_bounds: list[tuple[int, int]],
        raw_byte_offsets: list[int],
    ) -> tuple[TokenOffsetSpan, ...]:
        spans: list[TokenOffsetSpan] = []
        for match in TOKEN_REGEX.finditer(cleaned_text):
            c_start, c_end = match.span()
            if c_start >= len(char_bounds) or c_end - 1 >= len(char_bounds):
                continue
            r_start = char_bounds[c_start][0]
            r_end = char_bounds[c_end - 1][1]
            b_start = raw_byte_offsets[r_start]
            b_end = raw_byte_offsets[r_end]
            spans.append(
                TokenOffsetSpan(
                    token=match.group(0),
                    clean_start=c_start,
                    clean_end=c_end,
                    raw_char_start=r_start,
                    raw_char_end=r_end,
                    raw_byte_start=b_start,
                    raw_byte_end=b_end,
                    raw_slice=raw_text[r_start:r_end],
                )
            )
        return tuple(spans)

    @staticmethod
    def _match_first(lowered: str, pattern_table: tuple[tuple[str, tuple[str, ...]], ...]) -> str | None:
        for canonical, aliases in pattern_table:
            for alias in aliases:
                if alias in lowered:
                    return canonical
        return None

    def extract_anchors(self, cleaned_text: str) -> EntityAnchors:
        lowered = cleaned_text.lower()
        return EntityAnchors(
            unit_id=self._match_first(lowered, UNIT_PATTERNS),
            powerhouse_zone=self._match_first(lowered, ZONE_PATTERNS),
            gate_kind=self._match_first(lowered, GATE_PATTERNS),
            hoist_kind=self._match_first(lowered, HOIST_PATTERNS),
        )

    def lex_dialog(
        self,
        utterance: str,
        history: Iterable[DialogTurn] = (),
    ) -> LexedQuery:
        cleaned, bounds, byte_offsets, stripped = self.normalize_with_alignment(utterance)
        spans = self.tokenize_with_spans(utterance, cleaned, bounds, byte_offsets)
        current_anchors = self.extract_anchors(cleaned)

        carried_unit = current_anchors.unit_id
        carried_zone = current_anchors.powerhouse_zone
        carried_gate = current_anchors.gate_kind
        carried_hoist = current_anchors.hoist_kind

        hist_list = sorted(history, key=lambda t: t.turn_id)
        for turn in reversed(hist_list):
            hist_clean, _, _, _ = self.normalize_with_alignment(turn.utterance)
            hist_anchors = self.extract_anchors(hist_clean)
            if carried_unit is None and hist_anchors.unit_id is not None:
                carried_unit = hist_anchors.unit_id
            if carried_zone is None and hist_anchors.powerhouse_zone is not None:
                carried_zone = hist_anchors.powerhouse_zone
            if carried_gate is None and hist_anchors.gate_kind is not None:
                carried_gate = hist_anchors.gate_kind
            if carried_hoist is None and hist_anchors.hoist_kind is not None:
                carried_hoist = hist_anchors.hoist_kind

        resolved = EntityAnchors(
            unit_id=carried_unit,
            powerhouse_zone=carried_zone,
            gate_kind=carried_gate,
            hoist_kind=carried_hoist,
        )

        found_markers = tuple(m for m in ANAPHORIC_MARKERS if m in cleaned)
        prefix_tokens: list[str] = []
        if carried_unit and carried_unit != current_anchors.unit_id:
            prefix_tokens.append(carried_unit)
        if carried_zone and carried_zone != current_anchors.powerhouse_zone:
            prefix_tokens.append(carried_zone)
        if carried_gate and carried_gate != current_anchors.gate_kind:
            prefix_tokens.append(carried_gate)
        if carried_hoist and carried_hoist != current_anchors.hoist_kind:
            prefix_tokens.append(carried_hoist)

        coref_applied = bool(prefix_tokens) and (bool(found_markers) or bool(hist_list))
        if coref_applied:
            rewritten = f"[{' '.join(prefix_tokens)}] {cleaned}"
        else:
            rewritten = cleaned

        return LexedQuery(
            raw_utterance=utterance,
            cleaned_utterance=cleaned,
            rewritten_query=rewritten,
            stripped_char_count=stripped,
            token_spans=spans,
            extracted_anchors=current_anchors,
            resolved_anchors=resolved,
            coreference_applied=coref_applied,
            coreference_markers=found_markers,
        )
