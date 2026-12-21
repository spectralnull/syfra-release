import json
import unittest
from unittest.mock import patch

from research.controller import Controller
from research.journal import ResearchError
from research.paper_terms import check_paper_terms, explicit_order_modes, requested_reward
from research.tests.test_service import DEFAULT as SERVICE_DEFAULT, manifest
from research.validation import SMA_PRESET, check_profile, leverage_terms, text_guard

DEFAULT = {
    "initialCapitalUsdt": 1000,
    "minProfitFactorExclusive": 1.2,
    "maxDrawdownPctInclusive": 20,
    "factoryCpuCores": 3,
}


class FactoryBudgetTests(unittest.TestCase):
    def capabilities(self, limit):
        body = manifest()
        body["profileSchema"]["properties"]["factoryCpuCores"]["maximum"] = limit
        body["presetDefaults"] = {
            SERVICE_DEFAULT["preset"]: {"factoryCpuCores": 4},
            "small": {"factoryCpuCores": 1},
            "inherited": {},
        }
        with patch("research.controller.subprocess.run") as run:
            run.return_value.stdout = json.dumps({"status": 200, "body": body})
            code, result = Controller(".", ".")("capabilities")
        self.assertEqual(code, 200)
        return result

    def test_implicit_cores_respect_physical_limit_without_raising_smaller_defaults(self):
        for limit in (1, 2, 3, 8):
            with self.subTest(limit=limit):
                result = self.capabilities(limit)
                presets = result["presetDefaults"]
                self.assertEqual(result["defaults"], dict(SERVICE_DEFAULT, factoryCpuCores=min(3, limit)))
                self.assertEqual(presets[SERVICE_DEFAULT["preset"]], {"factoryCpuCores": min(4, limit)})
                self.assertEqual(presets["small"], {"factoryCpuCores": 1})
                self.assertEqual(presets["inherited"], {})
                effective = {**result["defaults"], **presets[SERVICE_DEFAULT["preset"]]}
                check_profile(effective, [], result)

    def test_explicit_cores_are_validated_without_silent_replacement(self):
        result = self.capabilities(2)
        for count in (1, 2):
            check_profile(dict(SERVICE_DEFAULT, factoryCpuCores=count), ["factoryCpuCores"], result)
        for count in (0, 3):
            with self.assertRaisesRegex(ResearchError, "factoryCpuCores"):
                check_profile(dict(SERVICE_DEFAULT, factoryCpuCores=count), ["factoryCpuCores"], result)


class ResearchValidationTests(unittest.TestCase):
    def test_paper_exclusions_do_not_mask_affirmative_live_or_pyramiding_requests(self):
        from research import composition, occ
        from research.validation import plain
        native = {"preset": composition.PRESET, "nativeStrategy": {}}
        original = {"preset": occ.PRESET, "strategyParameters": {"ema_period": 726}}
        for guard, profile, strategy in ((composition.guard, native, "Estratégia independente"),
                                         (occ.guard, original, "OCC EMA V1")):
            for exclusion in ("Não utilize contas Live e não envie ordens reais.",
                              "Sem Live.", "Não opere em conta real.", "Nunca execute ao vivo.",
                              "Não utilize\ncontas da BingX."):
                text = plain(strategy + ". Somente Paper. " + exclusion)
                with self.subTest(strategy=strategy, exclusion=exclusion):
                    self.assertIsNone(guard([text], profile))
                    for change in ("Use a conta Live.", "Envie ordens reais.", "Execute na BingX.",
                                   "Opere ao vivo.", "Use dinheiro real."):
                        self.assertEqual(guard([text + " " + plain(change)], profile)[0], "unsupported")
                        self.assertEqual(guard([text, plain(change)], profile)[0], "unsupported")
        self.assertIsNone(composition.guard(["sem piramidagem ativa. nao use stop loss."], native))
        for request in ("ative piramidagem", "use stop loss", "utilize take profit"):
            self.assertEqual(composition.guard(["nao use live, mas " + request], native)[0], "unsupported")

    def test_simulation_count_preserves_thousands_and_rejects_wrong_budgets(self):
        from research.mining import check_limits
        cfg = dict(trainDays=90, validationDays=30, folds=3, simulations=1000)
        for raw in ("1.000", "1000"):
            text = f"monte carlo com {raw} simulacoes"
            self.assertIsNone(check_limits(text, {"oosDays": 90}, cfg))
            with self.assertRaisesRegex(ResearchError, "simulations"):
                check_limits(text, {"oosDays": 90}, dict(cfg,simulations=200))
        for raw in ("2.000", "1.00", "1,5", "-1000"):
            with self.assertRaises(ResearchError):
                check_limits(f"{raw} simulacoes", {"oosDays": 90}, cfg)

    def test_reversal_leg_and_margin_share_do_not_override_concurrent_slots(self):
        from research.validation import position_slot_values, plain
        from research.sizing_terms import requested_position_sizing
        rule = ("Divida a margem dedicada ao Monitor em 27 parcelas iguais. "
                "Utilize no máximo uma parcela de margem por posição.")
        for leg in ("abra uma posição na direção oposta", "abrir 1 posição oposta",
                    "abra uma posição\nno sentido oposto"):
            text = f"Encerre a posição e {leg}. {rule}"
            self.assertEqual(position_slot_values(text, []), {27})
            self.assertEqual(requested_position_sizing(plain(text), []), "margin_per_slot")
            self.assertEqual(position_slot_values(text + " Abra uma posição simultânea.", []), {1, 27})
        for conflict in ("Use nominal fixo por entrada.", "Use 50% da margem por posição.",
                         "Não use uma parcela de margem por posição."):
            with self.assertRaises(ValueError):
                requested_position_sizing(plain(rule + " " + conflict), [])

    def test_equal_shares_and_redundant_percentage_must_agree_exactly(self):
        from research.validation import plain, position_slot_values
        from research.sizing_terms import requested_sizing_terms
        from execution.campaign_policy import funded_policy

        rule = ("Divida a margem dedicada ao Monitor em 20 parcelas\niguais. "
                "Use uma parcela de margem por posição,\nequivalente a 5% da margem total dedicada ao Monitor. "
                "Não redistribua a margem das vagas desocupadas\nentre as posições existentes.")
        for slots, pct in ((20, "5"), (8, "12,5")):
            text = plain(rule.replace("20 parcelas", f"{slots} parcelas").replace("5%", f"{pct}%"))
            self.assertEqual(position_slot_values(text, []), {slots})
            mode, fixed = requested_sizing_terms(text, [], allow_fixed_margin=True)
            self.assertEqual((mode, fixed), ("margin_per_slot", None))
            policy = dict(positionSizing=mode, maxPositions=slots, useVenueLeverage=True,
                          budgetUsdt="100", reviewedMarginUsdt="100", orderCapUsdt="100")
            for available in (100, 60):
                cap = funded_policy(policy, available)["orderCapUsdt"]
                self.assertEqual(cap, pct.replace(",", "."))
        for bad in (rule.replace("5%", "5,00000000001%"), rule.replace("20 parcelas", "10 parcelas"),
                    rule.split(". ", 1)[1], rule.replace("Divida", "Não divida"),
                    rule + " Use 50% da margem por posição.", rule + " Use margem fixa de 10 USDT por vaga."):
            with self.assertRaises(ValueError):
                requested_sizing_terms(plain(bad), [], allow_fixed_margin=True)

    def test_sma_research_preserves_named_contracts_direction_and_timeframe(self):
        text = "SMA Crossover da QuantInsight em candles de 2h. Teste apenas BTCUSDT e ETHUSDT perpétuos da Bybit."
        profile = {**DEFAULT, "preset": SMA_PRESET, "timeframe": "2h",
                   "symbolUniverse": "selected_crypto_usdt_perpetuals", "symbols": ["BTCUSDT", "ETHUSDT"]}
        self.assertIsNone(text_guard(text, [], profile, timeframes=("15m", "2h")))
        with self.assertRaisesRegex(ResearchError, "seleção"):
            text_guard(text, [], {**profile, "symbols": ["ETHUSDT"]}, timeframes=("15m", "2h"))
        with self.assertRaisesRegex(ResearchError, "SMA Crossover"):
            text_guard(text, [], {**profile, "preset": "zustmme.bybit.pivot_sweep.v5"}, timeframes=("2h",))
        self.assertEqual(text_guard(text.replace("2h", "15m"), [], profile, timeframes=("15m", "2h"))[0], "unsupported")

    def test_sweep_timeframe_is_independent_of_the_entry_deadline(self):
        frames = ("15m", "2h")
        for duration in ("2h", "duas horas", "120 minutos"):
            text = f"Use candles fechados de {duration}. Avalie a entrada até 120 segundos após o fechamento."
            profile = {**DEFAULT, "entryWindowSeconds": 120}
            with self.subTest(duration=duration):
                with self.assertRaisesRegex(ResearchError, "timeframe=2h"):
                    text_guard(text, [], profile, timeframes=frames)
                self.assertIsNone(text_guard(text, [], {**profile, "timeframe": "2h"}, timeframes=frames))
        self.assertIsNone(text_guard("Use candles de 15m. Prazo de entrada de 2 horas.",
                                     [], {**DEFAULT, "entryWindowSeconds": 7200}, timeframes=frames))
        self.assertIsNone(text_guard("Use candles de 2h para o sinal e candles de 1m para simular os fills.",
                                     [], {**DEFAULT, "timeframe": "2h"}, timeframes=frames))
        answer = [{"question": "Qual timeframe confirma o sweep?", "answer": "2h"}]
        self.assertIsNone(text_guard("Use candles de 15m.", answer, {**DEFAULT, "timeframe": "2h"}, timeframes=frames))
        self.assertEqual(text_guard("Use candles de 2h.", [], DEFAULT)[0], "unsupported")

    def test_paper_modes_bind_each_leg_and_preserve_explicit_reward(self):
        for name, mode in (("Market Order", "market"), ("Limit Order GTC", "limit_gtc"),
                           ("Chase Order único", "chase_once"), ("Chase Order contínuo", "chase_continuous")):
            self.assertEqual(explicit_order_modes(f"Entrada {name} e saída {name}.", []),
                             {"entryMode": mode, "exitMode": mode})
            self.assertEqual(explicit_order_modes(f"Entrada a mercado. Alvo com GTC. Stop com {name} no Paper.", []),
                             {"entryMode": "market", "exitMode": "limit_gtc", "stopMode": mode})
        self.assertEqual(explicit_order_modes("Use Chase contínuo no take profit e GTC para o stop loss.", []),
                         {"exitMode": "chase_continuous", "stopMode": "limit_gtc"})
        self.assertEqual(explicit_order_modes("No Paper, use Chase único para a entrada e Market Order para a saída.", []),
                         {"entryMode": "chase_once", "exitMode": "market"})
        self.assertEqual(requested_reward("Risco/retorno de 1:20. Use alvo a 20R.", []), 20)
        self.assertIsNone(requested_reward("Inicie o monitor às 1:30 UTC.", []))
        with self.assertRaisesRegex(ValueError, "mesmo alvo"):
            requested_reward("Risco/retorno de 1:6. Take profit em entrada + 3 × 1R.", [])
        edited = ("Use Market Order para a entrada e Chase contínuo para a saída. Alvo em 3R.\n"
                  "Configuração de execução Paper (substitui escolhas anteriores):\n"
                  "Entrada com Chase Order único no Paper. Fixe o alvo em 6R.\n"
                  "Fim da configuração de execução Paper.\nUse 4 núcleos no Factory.")
        self.assertEqual(explicit_order_modes(edited, []), {"entryMode": "chase_once", "exitMode": "chase_continuous"})
        self.assertEqual(requested_reward(edited, []), 6)

    def test_paper_stop_method_requires_a_protective_exit(self):
        timed = {
            **DEFAULT,
            "paperExecution": {"entryMode": "market", "exitMode": "limit_gtc"},
        }
        text = "Entrada a mercado. Saída com GTC após o prazo."
        self.assertIsNone(check_paper_terms(text, [], timed, None))
        default_stop = {**timed, "paperExecution": {**timed["paperExecution"], "stopMode": "market"}}
        self.assertIsNone(check_paper_terms(text, [], default_stop, None))
        with self.assertRaisesRegex(ValueError, "stop no extremo do sweep"):
            check_paper_terms(text + " Stop com Chase único no Paper.", [], timed, None)
        with self.assertRaisesRegex(ValueError, "alvo em R"):
            check_paper_terms(text + " Stop a mercado.", [], default_stop, None)

        with_stop = {**timed, "paperExecution": {**timed["paperExecution"], "stopMode": "chase_once"}}
        with self.assertRaisesRegex(ValueError, "alvo em R"):
            check_paper_terms(text, [], with_stop, None)

        protected = {**with_stop, "exitMode": "sweep_wick_3r", "riskRewardMultiple": 3}
        self.assertIsNone(check_paper_terms(
            "Entrada a mercado. Alvo com GTC. Stop com Chase único no Paper.", [], protected, None,
        ))

    def test_wick_exit_cannot_be_silently_replaced_by_timed_exit(self):
        text = "Use o Liquidity Sweep. Substitua a saída por tempo por stop no pavio e take profit de 1:3."
        self.assertEqual(text_guard(text, [], DEFAULT)[0], "unsupported")
        with self.assertRaisesRegex(ResearchError, "exitMode=sweep_wick_3r"):
            text_guard(text, [], DEFAULT, supports_wick_exit=True)
        self.assertIsNone(text_guard(text, [], dict(DEFAULT, exitMode="sweep_wick_3r"), supports_wick_exit=True))

    def test_plural_entry_deadline_and_complete_utc_holdout_survive_translation(self):
        text = ("Avalie e admita novas entradas até 120 segundos após o fechamento do candle de sinal. "
                "Reserve os últimos 30 dias UTC completos para o teste fora da amostra.")
        self.assertIsNone(text_guard(text, [], dict(DEFAULT, entryWindowSeconds=120, oosDays=30)))
        with self.assertRaisesRegex(ResearchError, "entryWindowSeconds=120"):
            text_guard(text, [], dict(DEFAULT, entryWindowSeconds=30, oosDays=30))
        self.assertEqual(text_guard(text, [], dict(DEFAULT, entryWindowSeconds=120, oosDays=60))[0], "clarification")

    def test_entry_duration_survives_interpretation_in_seconds_minutes_and_hours(self):
        rule = {"type": "integer", "minimum": 1}
        manifest = {"profileSchema": {"properties": {"entryWindowSeconds": rule}}, "defaults": {}}
        for phrase, seconds in (("120 segundos", 120), ("2 minutos", 120), ("1 hora", 3600),
                                ("uma hora", 3600), ("3.600 segundos", 3600), ("1 h e 30 minutos", 5400),
                                ("0,5 hora", 1800)):
            with self.subTest(phrase=phrase):
                text = f"Use candles de 15 minutos. Avalie e admita a entrada até {phrase} após o fechamento."
                profile = {"entryWindowSeconds": seconds}
                check_profile(profile, list(profile), manifest)
                self.assertIsNone(text_guard(text, [], profile))
                with self.assertRaisesRegex(ResearchError, f"entryWindowSeconds={seconds}"):
                    text_guard(text, [], {"entryWindowSeconds": 30})
        answers = [{"question": "Qual prazo deve valer para a entrada?", "answer": "Use uma hora."}]
        self.assertIsNone(text_guard("Prazo de entrada de 120 segundos.", answers, {"entryWindowSeconds": 3600}))
        self.assertIsNone(text_guard("Use candles de uma hora.", [], {"entryWindowSeconds": 30}))
        # Respect bounds explicitly published by a different worker.
        rule["maximum"] = 90
        with self.assertRaisesRegex(ResearchError, "limites do worker"):
            check_profile({"entryWindowSeconds": 120}, ["entryWindowSeconds"], manifest)

    def test_equal_margin_shares_must_match_the_concurrent_position_limit(self):
        text = "Divida em 8 parcelas iguais e use uma parcela por posição, com até 3 posições simultâneas."
        self.assertEqual(text_guard(text, [], dict(DEFAULT, maxPositions=3), supports_max_positions=True)[0], "clarification")

    def test_simultaneous_positions_survive_free_text_interpretation(self):
        for text in ("Abra até 3 posições simultâneas.", "No máximo três posições ao mesmo tempo.",
                     "Posições simultâneas: 3. Use 3 núcleos no Factory.", "3 concurrent positions"):
            with self.subTest(text=text):
                for plan in (DEFAULT, dict(DEFAULT, maxPositions=1)):
                    with self.assertRaisesRegex(ResearchError, "maxPositions=3"):
                        text_guard(text, [], plan, supports_max_positions=True)
                self.assertIsNone(text_guard(text, [], dict(DEFAULT, maxPositions=3), supports_max_positions=True))
                self.assertEqual(text_guard(text, [], DEFAULT)[0], "unsupported")
        self.assertIsNone(text_guard("Use 3 núcleos no Factory.", [], DEFAULT))
        self.assertIsNone(text_guard("Treine com 3 posições encerradas.", [], DEFAULT, supports_max_positions=True))
        self.assertIsNone(text_guard("No backtest, divida a margem do Monitor em 3 posições. "
                                     "No live, divida entre 10 vagas.", [], dict(DEFAULT, maxPositions=10),
                                     supports_max_positions=True))
        # Optional fields need explicit provenance, including on workers that omit legacy defaults.
        manifest = {"defaults": {}, "profileSchema": {"required": [], "properties": {
            "maxPositions": {"type": "integer", "minimum": 1, "maximum": 256}}}}
        check_profile({}, [], manifest)
        check_profile({"maxPositions": 3}, ["maxPositions"], manifest)
        with self.assertRaises(ResearchError):
            check_profile({"maxPositions": 3}, [], manifest)

    def test_live_leverage_refines_the_factory_ceiling(self):
        for text in ("Alavancagem padrão para 10x, em todos os ativos.", "Até 10× de alavancagem.",
                     "Teto de leverage de 10", "Alavancagem de 10,0 vezes"):
            with self.subTest(text=text):
                self.assertEqual(leverage_terms(text, [], 10)[0]["maxLeverage"], "10")
                self.assertEqual(leverage_terms(text, [], None)[1][0], "unsupported")
        self.assertEqual(leverage_terms("Até 5× de alavancagem por ativo", [], 10), ({"maxLeverage": "5"}, None))
        self.assertEqual(leverage_terms("Alavancagem padrão de 5,50× por ativo.", [], 10),
                         ({"maxLeverage": "5.5", "exactLeverage": True}, None))
        for other_limit in ("spread máximo de 20 bps", "no máximo 3 posições"):
            self.assertEqual(leverage_terms("Alavancagem padrão de 5x por ativo e " + other_limit, [], 10),
                             ({"maxLeverage": "5", "exactLeverage": True}, None))
        for invalid in ("0", "0.5", "-2", "11"):
            self.assertEqual(leverage_terms("Use alavancagem de " + invalid + "x", [], 10)[1][0], "unsupported")
        for clause in ("Backtest com 10× de alavancagem.", "Use alavancagem de 10x no backtest."):
            self.assertEqual(leverage_terms(clause, [], 10), ({}, None))
        conflict = "Alavancagem de 5x ou 10x"
        self.assertEqual(leverage_terms(conflict, [], 10)[1][0], "clarification")
        self.assertEqual(leverage_terms("Não use alavancagem de 10x.", [], 10)[1][0], "clarification")
        answers = [{"question": "Qual teto de alavancagem live?", "answer": "Prefiro 10×."}]
        self.assertEqual(leverage_terms(conflict, answers, 10), ({"maxLeverage": "10"}, None))
        self.assertEqual(leverage_terms("Repita o backtest 5 vezes.", [], 10), ({}, None))
        with self.assertRaises(ResearchError):
            check_profile({"livePolicyVersion": 2.0}, [], {
                "profileSchema": {"properties": {"livePolicyVersion": {"type": "integer", "const": 2}}}
            })

    def test_price_pivots_with_explicitly_negated_heatmap(self):
        for clause in (
            "sem usar heatmap",
            "sem o uso de um heatmap",
            "não quero utilizar o heatmap",
            "dispenso o heatmap de volume monetário de liquidações",
        ):
            with self.subTest(clause=clause):
                self.assertIsNone(text_guard("Use os pivôs de preço, " + clause, [], DEFAULT))
        for clause in (
            "sem usar heatmap global, mas exijo heatmap monetário",
            "use volume monetário de liquidações",
        ):
            with self.subTest(clause=clause):
                self.assertEqual(text_guard(clause, [], DEFAULT)[0], "unsupported")

    def test_natural_currency_clarifications_complete_the_original_request(self):
        original = "Capital inicial: 1000 ou capital inicial: 2500."
        question = "Qual capital será usado na pesquisa?"
        for reply in (
            "Prefiro 2.500 USDT.",
            "Use capital inicial de 2.500 USDT por backtest.",
            "O capital inicial por backtest de 2.500 USDT é o escolhido.",
            "Pode usar 2.500 USDT por backtest.",
            "2500",
        ):
            responses = [{"question": question, "answer": reply}]
            with self.subTest(reply=reply):
                self.assertIsNone(text_guard(original, responses, dict(DEFAULT, initialCapitalUsdt=2500)))
                self.assertEqual(text_guard(original, responses, DEFAULT)[0], "clarification")
        self.assertEqual(text_guard(original, [], DEFAULT)[0], "clarification")

    def test_foreign_or_percent_units_cannot_be_read_as_usdt_or_profit_factor(self):
        for text in ("Capital inicial: 1 BTC", "Capital por backtest de R$ 1", "capital inicial: EUR 1"):
            with self.subTest(text=text):
                self.assertEqual(text_guard(text, [], dict(DEFAULT, initialCapitalUsdt=1))[0], "unsupported")
        self.assertIsNone(text_guard("Capital inicial: USDT 1.000", [], DEFAULT))
        self.assertEqual(text_guard("PF > 1,2%", [], DEFAULT)[0], "unsupported")
        self.assertEqual(
            text_guard(
                "Capital 1000",
                [{"question": "Qual capital?", "answer": "Prefiro 1 BTC."}],
                dict(DEFAULT, initialCapitalUsdt=1),
            )[0],
            "unsupported",
        )

    def test_fixed_quote_belongs_to_the_strategy_independently_of_backtest_capital(self):
        profile = dict(DEFAULT, fixedQuoteUsdt=15.5)
        for clause in (
            "nominal fixo por entrada de 15,50 USDT",
            "15,5 USDT por operação",
            "valor da ordem: 15,50",
        ):
            self.assertIsNone(text_guard("1.000 USDT de capital inicial. " + clause, [], profile))
            self.assertEqual(text_guard(clause, [], dict(profile, fixedQuoteUsdt=250))[0], "clarification")
        for clause in ("nominal de 15,50%", "nominal 15,5 BTC", "15,5% por entrada"):
            self.assertEqual(text_guard(clause, [], profile)[0], "unsupported")
        self.assertIsNone(
            text_guard(
                "capital inicial de 1000",
                [
                    {"question": "Qual nominal por entrada em USDT?", "answer": "15,5 USDT"},
                ],
                profile,
            )
        )

    def test_pf_is_exclusive_and_drawdown_is_inclusive(self):
        for op in ("=<", "<=", "≤"):
            self.assertIsNone(text_guard("PF > 1,2 e DD " + op + " 20%", [], DEFAULT))
        for clause in ("PF >= 1,2", "PF => 1,2", "PF ≥ 1,2", "DD < 20%", "DD = 20%"):
            self.assertEqual(text_guard(clause, [], DEFAULT)[0], "unsupported")

    def test_manifest_boundaries_precision_and_explicit_values(self):
        key = "maxDrawdownPctInclusive"
        manifest = {
            "profileSchema": {
                "properties": {key: {"type": "number", "minimum": 0, "maximum": 100, "multipleOf": 0.000001}}
            },
            "defaults": {key: 20},
        }
        for value in (0, 0.000001, 100):
            check_profile({key: value}, [key], manifest)
        for value in (-0.000001, 100.000001, 0.0000001, True, float("nan"), "20"):
            with self.subTest(value=value), self.assertRaises(ResearchError):
                check_profile({key: value}, [key], manifest)
        with self.assertRaises(ResearchError):
            check_profile({key: 10}, [], manifest)
