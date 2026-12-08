import unittest

from hydro_gate_rag.hoist_dialog_lexer import DialogTurn, HoistDialogLexerService


class TestHoistDialogLexer(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = HoistDialogLexerService()

    def test_nfkc_bom_emoji_exact_char_and_byte_offsets(self) -> None:
        raw = "\ufeff\u200b１号机⚙️上水库进水口闸门油压１４．０ＭＰａ🔧\u200d"
        res = self.svc.lex_dialog(raw)
        self.assertEqual(res.cleaned_utterance, "1号机上水库进水口闸门油压14.0MPa")
        self.assertGreaterEqual(res.stripped_char_count, 5)
        raw_bytes = raw.encode("utf-8")
        for span in res.token_spans:
            sliced_chars = raw[span.raw_char_start : span.raw_char_end]
            sliced_bytes = raw_bytes[span.raw_byte_start : span.raw_byte_end].decode("utf-8")
            self.assertEqual(sliced_chars, span.raw_slice)
            self.assertEqual(sliced_bytes, span.raw_slice)

    def test_combining_mark_and_mixed_ascii_byte_alignment(self) -> None:
        raw = "e\u0301 2号机GATE-INTAKE-2 油压16.5MPa"
        res = self.svc.lex_dialog(raw)
        raw_bytes = raw.encode("utf-8")
        tokens = {s.token: s for s in res.token_spans}
        self.assertIn("2", tokens)
        self.assertIn("GATE-INTAKE-2", tokens)
        gate_span = tokens["GATE-INTAKE-2"]
        self.assertEqual(raw[gate_span.raw_char_start : gate_span.raw_char_end], "GATE-INTAKE-2")
        self.assertEqual(raw_bytes[gate_span.raw_byte_start : gate_span.raw_byte_end], b"GATE-INTAKE-2")

    def test_multiturn_coreference_carries_unit_zone_and_gate(self) -> None:
        history = [
            DialogTurn(turn_id=1, role="operator", utterance="1号机上水库进水口事故闸门充水平压要求是多少？"),
        ]
        res = self.svc.lex_dialog("那台双向液压启闭机油压不够怎么闭锁？", history=history)
        self.assertTrue(res.coreference_applied)
        self.assertEqual(res.resolved_anchors.unit_id, "UNIT-1")
        self.assertEqual(res.resolved_anchors.powerhouse_zone, "UPPER_INTAKE")
        self.assertEqual(res.resolved_anchors.gate_kind, "GATE-INTAKE")
        self.assertEqual(res.resolved_anchors.hoist_kind, "HOIST-HYD")
        self.assertIn("UNIT-1", res.rewritten_query)
        self.assertIn("那台", res.coreference_markers)

    def test_latest_turn_overrides_older_unit_anchor(self) -> None:
        history = [
            DialogTurn(turn_id=1, role="operator", utterance="1号机进水口事故闸门检查"),
            DialogTurn(turn_id=2, role="operator", utterance="改查3号机下水库尾水检修闸门"),
        ]
        res = self.svc.lex_dialog("它对应的卷扬机起吊速度是多少？", history=history)
        self.assertEqual(res.resolved_anchors.unit_id, "UNIT-3")
        self.assertEqual(res.resolved_anchors.powerhouse_zone, "LOWER_TAILRACE")
        self.assertEqual(res.resolved_anchors.hoist_kind, "HOIST-WINCH")

    def test_empty_or_whitespace_only_input_yields_empty_spans(self) -> None:
        res = self.svc.lex_dialog("\ufeff\u200b   ⚙️  ")
        self.assertEqual(res.cleaned_utterance, "")
        self.assertEqual(res.token_spans, ())
        self.assertFalse(res.coreference_applied)

    def test_non_string_input_raises_type_error(self) -> None:
        with self.assertRaises(TypeError):
            self.svc.normalize_with_alignment(12345)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
