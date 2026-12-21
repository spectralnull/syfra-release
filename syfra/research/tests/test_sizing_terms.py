import unittest
from decimal import Decimal

from research.sizing_terms import QUESTION, requested_fixed_margin, requested_sizing_terms
from research.validation import plain, position_slot_values, text_guard


REQUEST = "20 USDT para cada posição. No máximo, 5 vagas. Ou seja, abrir 5 posições no máximo, usando 20 USDT de margem cada."
QUESTION_FOLDED = plain(QUESTION)


class SizingTermsTests(unittest.TestCase):
    def test_profit_on_initial_margin_is_not_a_slot_limit(self):
        tp = "Take Profit de 15% de ROI sobre a margem inicial da posição."
        split = "Divida a margem dedicada ao Monitor em 5 parcelas iguais."
        for text in (split+" "+tp, tp+" "+split, split+" TP de 7,25% sobre a margem inicial."):
            self.assertEqual(requested_sizing_terms(plain(text), [], allow_fixed_margin=True),
                             ("margin_per_slot", None))
        self.assertEqual(requested_sizing_terms(plain(tp), [], allow_fixed_margin=True), (None, None))
        with self.assertRaises(ValueError):
            requested_sizing_terms(plain(split+" "+tp+" Use 15% da margem do Monitor por posição."), [])

    def test_refusing_nominal_does_not_select_it_or_hide_another_instruction(self):
        split = "Divida a margem do Monitor em 27 parcelas iguais."
        for refusal in ("Não utilize nominal fixo por entrada.", "Não use um nominal fixo.",
                        "Sem nominal fixo por operação.", "Não utilize\nnominal fixo por entrada."):
            for fixed in (False, True):
                with self.subTest(refusal=refusal, fixed=fixed):
                    text = plain(refusal + "\n" + split)
                    self.assertEqual(requested_sizing_terms(text, [], allow_fixed_margin=fixed), ("margin_per_slot", None))
                    with self.assertRaises(ValueError):
                        requested_sizing_terms(text + " Use nominal fixo por ordem no Monitor.", [], allow_fixed_margin=fixed)
        self.assertEqual(requested_sizing_terms("nao use nominal fixo por entrada.", []), (None, None))
        self.assertEqual(requested_sizing_terms("nao use nominal fixo. 20 usdt de margem por vaga.", [],
                                                allow_fixed_margin=True), ("margin_per_slot", Decimal(20)))

    def test_equal_shares_need_a_consistent_count_and_per_position_scope(self):
        share = "A margem de cada posição deve corresponder a, no máximo,\n1/27 da margem dedicada ao Monitor."
        split = " Divida a margem dedicada ao Monitor em 27 parcelas iguais."
        limit = " Use até 27 posições simultâneas."
        for text in (share, split, share + split + limit, "27 posições ao máximo. " + split):
            self.assertEqual(position_slot_values(text, []), {27})
            for messages in ((plain(text), []), ("nominal fixo", [(QUESTION_FOLDED, plain(text))])):
                self.assertEqual(requested_sizing_terms(*messages, allow_fixed_margin=True), ("margin_per_slot", None))
        for text in (share.replace("/27", "/26") + split + limit, share + split.replace("27", "26") + limit):
            self.assertEqual(position_slot_values(text, []), {26, 27})
            status, reason = text_guard(text, [], {"maxPositions": 27}, supports_max_positions=True)
            self.assertEqual(status, "clarification")
            self.assertIn("conflitantes", reason)
        for text in (share.replace("1/27", "2/27"), share.replace("1/27", "1/0"),
                     "Divida 1/27 da margem dedicada ao Monitor em 27 posições.",
                     "Não divida a margem em 27 parcelas iguais.", "Talvez divida a margem em 27 parcelas iguais.",
                     "20 USDT de margem por posição." + split, "Use 50% da margem em 27 parcelas iguais."):
            with self.subTest(text=text), self.assertRaises(ValueError):
                requested_sizing_terms(plain(text), [], allow_fixed_margin=True)
        self.assertFalse(position_slot_values("No backtest, divida a margem em 12 parcelas iguais.", []))
        self.assertFalse(position_slot_values("Divida o pagamento em 12 parcelas iguais.", []))

    def test_accepts_fixed_margin_after_amount_alongside_backtest_notional(self):
        thesis = plain("Use 100 USDT de capital inicial por backtest e nominal fixo de 200 USDT por entrada no backtest. "
                       "Use a conta BingX selecionada para o Monitor.")
        rules = plain("Use 20 USDT de margem fixa por posição, até cinco posições simultâneas.")
        for text, replies in ((thesis + " " + rules, []), (thesis, [(QUESTION_FOLDED, rules)])):
            with self.subTest(text=text, replies=replies):
                self.assertEqual(requested_sizing_terms(text, replies, allow_fixed_margin=True),
                                 ("margin_per_slot", Decimal(20)))

    def test_accepts_the_same_fixed_margin_as_thesis_and_clarification(self):
        answer = plain(REQUEST)
        for text, replies in ((answer, []), ("", [(QUESTION_FOLDED, answer)])):
            with self.subTest(text=text, replies=replies):
                self.assertEqual(requested_fixed_margin(text, replies), Decimal(20))
                self.assertEqual(requested_sizing_terms(text, replies, allow_fixed_margin=True),
                                 ("margin_per_slot", Decimal(20)))

    def test_preserves_nominal_and_equal_division_as_distinct_choices(self):
        for text, expected in (
            ("Nominal fixo de 20 USDT por ordem.", (None, None)),
            ("Divida a margem dedicada ao Monitor em cinco vagas.", ("margin_per_slot", None)),
            ("Margem por vaga: 20,50 USDT.", ("margin_per_slot", Decimal("20.50"))),
            ("No backtest, use 100 USDT de margem por posição.", (None, None)),
            ("Margem de 20 USDT por ordem. No backtest, use nominal fixo de 200 USDT por ordem.",
             ("margin_per_slot", Decimal(20))),
        ):
            with self.subTest(text=text):
                self.assertEqual(requested_sizing_terms(plain(text), [], allow_fixed_margin=True), expected)

    def test_latest_sizing_clarification_overrides_original_thesis(self):
        text = plain(REQUEST)
        for answer, expected in (("nominal", (None, None)), ("margem por vaga", ("margin_per_slot", None)),
                                 ("30 USDT de margem por vaga", ("margin_per_slot", Decimal(30)))):
            with self.subTest(answer=answer):
                self.assertEqual(requested_sizing_terms(text, [(QUESTION_FOLDED, plain(answer))], allow_fixed_margin=True),
                                 expected)

    def test_conflicting_or_uncertain_fixed_directives_still_require_clarification(self):
        for text in (REQUEST.replace("20", "30", 1),
                     "Use 20 USDT de margem por posição ou 30 USDT de margem por posição.",
                     "Não use margem de 20 USDT por posição.",
                     "Abra as posições com -20 USDT de margem cada.",
                     "Use 20 USDT de margem por posição. Divida a margem do Monitor em cinco vagas.",
                     "Use 20 USDT de margem por posição. Use nominal fixo por ordem no Monitor."):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "Como dimensionar"):
                requested_fixed_margin(plain(text), [])

    def test_unsupported_destinations_keep_the_previous_sizing_behavior(self):
        for text, replies in ((plain(REQUEST), []), ("", [(QUESTION_FOLDED, plain(REQUEST))])):
            with self.subTest(text=text, replies=replies), self.assertRaisesRegex(ValueError, "Como dimensionar"):
                requested_sizing_terms(text, replies)
