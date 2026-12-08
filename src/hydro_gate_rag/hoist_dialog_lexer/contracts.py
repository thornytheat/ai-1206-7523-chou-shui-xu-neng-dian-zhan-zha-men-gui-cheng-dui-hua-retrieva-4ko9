"""Data contracts and domain entity patterns for multi-turn hydropower dialog lexing."""

from __future__ import annotations

from dataclasses import dataclass, field


ZERO_WIDTH_CODEPOINTS = frozenset({
    "\ufeff",
    "\u200b",
    "\u200c",
    "\u200d",
    "\u200e",
    "\u200f",
    "\u2060",
    "\u2061",
    "\u2062",
    "\u2063",
    "\u00ad",
})

UNIT_PATTERNS = (
    ("UNIT-1", ("1号机", "1#机", "一号机", "unit-1", "unit1")),
    ("UNIT-2", ("2号机", "2#机", "二号机", "unit-2", "unit2")),
    ("UNIT-3", ("3号机", "3#机", "三号机", "unit-3", "unit3")),
    ("UNIT-4", ("4号机", "4#机", "四号机", "unit-4", "unit4")),
)

ZONE_PATTERNS = (
    ("UPPER_INTAKE", ("上水库", "进水口", "upper_intake")),
    ("UNDERGROUND_PH_A", ("地下厂房a", "厂房a", "a厂房", "underground_ph_a")),
    ("UNDERGROUND_PH_B", ("地下厂房b", "厂房b", "b厂房", "underground_ph_b")),
    ("LOWER_TAILRACE", ("下水库", "尾水", "尾水管", "lower_tailrace")),
    ("GIS_SWITCHYARD", ("gis", "开关站")),
)

GATE_PATTERNS = (
    ("GATE-INTAKE", ("进水口事故闸门", "事故闸门", "进水口闸门", "事故门")),
    ("GATE-TAILRACE", ("尾水检修闸门", "尾水闸门", "尾水门")),
    ("GATE-DRAFT", ("尾水管检修门", "尾水管闸门")),
)

HOIST_PATTERNS = (
    ("HOIST-HYD", ("双向液压启闭机", "液压启闭机", "压油装置", "液压缸", "油压")),
    ("HOIST-WINCH", ("固定卷扬启闭机", "卷扬启闭机", "卷扬机", "钢丝绳")),
)

ANAPHORIC_MARKERS = (
    "那台",
    "该台",
    "这台",
    "该机组",
    "这台机组",
    "它",
    "上述闸门",
    "该闸门",
    "同厂房",
    "刚才那个",
    "那扇门",
)


@dataclass(frozen=True)
class DialogTurn:
    turn_id: int
    role: str
    utterance: str


@dataclass(frozen=True)
class TokenOffsetSpan:
    token: str
    clean_start: int
    clean_end: int
    raw_char_start: int
    raw_char_end: int
    raw_byte_start: int
    raw_byte_end: int
    raw_slice: str


@dataclass(frozen=True)
class EntityAnchors:
    unit_id: str | None = None
    powerhouse_zone: str | None = None
    gate_kind: str | None = None
    hoist_kind: str | None = None


@dataclass(frozen=True)
class LexedQuery:
    raw_utterance: str
    cleaned_utterance: str
    rewritten_query: str
    stripped_char_count: int
    token_spans: tuple[TokenOffsetSpan, ...]
    extracted_anchors: EntityAnchors
    resolved_anchors: EntityAnchors
    coreference_applied: bool
    coreference_markers: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "raw_utterance": self.raw_utterance,
            "cleaned_utterance": self.cleaned_utterance,
            "rewritten_query": self.rewritten_query,
            "stripped_char_count": self.stripped_char_count,
            "coreference_applied": self.coreference_applied,
            "coreference_markers": list(self.coreference_markers),
            "extracted_anchors": {
                "unit_id": self.extracted_anchors.unit_id,
                "powerhouse_zone": self.extracted_anchors.powerhouse_zone,
                "gate_kind": self.extracted_anchors.gate_kind,
                "hoist_kind": self.extracted_anchors.hoist_kind,
            },
            "resolved_anchors": {
                "unit_id": self.resolved_anchors.unit_id,
                "powerhouse_zone": self.resolved_anchors.powerhouse_zone,
                "gate_kind": self.resolved_anchors.gate_kind,
                "hoist_kind": self.resolved_anchors.hoist_kind,
            },
            "token_spans": [
                {
                    "token": s.token,
                    "clean_span": [s.clean_start, s.clean_end],
                    "raw_char_span": [s.raw_char_start, s.raw_char_end],
                    "raw_byte_span": [s.raw_byte_start, s.raw_byte_end],
                    "raw_slice": s.raw_slice,
                }
                for s in self.token_spans
            ],
        }
