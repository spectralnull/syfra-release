import unittest
from decimal import Decimal as D
from types import SimpleNamespace

from campaign import campaign_profile
from factory.v6_research import directions, exit_name
from factory.v6_report import compare, counts, metrics, report, retention
from ledger import simulate
from market import DAY, STEP
from prepare_research import prepare
from research_profile import DEFAULT_PROFILE, V6_PRESET, V6_EXITS, normalize_profile

BASE = dict(DEFAULT_PROFILE, preset=V6_PRESET, oosDays=1)
PAPER = dict(BASE, paperExecution=dict(entryMode="market", exitMode="market"))
SPEC = SimpleNamespace(
    tick_size=D(".01"), quantity_step=D(".01"), minimum_quantity=D(".01"), minimum_notional=D("1")
)


def event(i, preserve):
    return dict(
        event_id=str(i),
        open_ms=i * STEP,
        side="long",
        v5=True,
        v6a=preserve,
        classification="preserved" if preserve else "vetoed",
    )


def trial(events, floor=None):
    prices = {i * STEP: (D(100), D(100)) for i in range(96)}
    markets = prices, prices, {}, DAY
    research = dict(BASE)
    if floor is not None:
        research["minClosedTrades"] = floor
    outputs = directions("BTCUSDT", list(prices), prices, events, [], 250, 8)
    results = {
        k: simulate(None, markets, native, SPEC, 8, 0, DAY, profile=research) for k, native in outputs.items()
    }
    return compare(events, results, research, 0, DAY, "T8"), results


class V6Tests(unittest.TestCase):
    def test_version_exits_observer_and_floor_are_pinned(self):
        snap = SimpleNamespace(snapshot_id="d" * 64, available_at_ms=1795867200000)
        variants = [
            DEFAULT_PROFILE,
            BASE,
            dict(BASE, observeV6B=True),
            dict(BASE, minClosedTrades=5),
            dict(BASE, sweepExits="T8"),
            dict(BASE, exitMode="sweep_wick_3r"),
            PAPER,
        ]
        profiles = [campaign_profile(snap, p) for p in variants]
        self.assertEqual(len({p["campaign_id"] for p in profiles}), len(variants))
        self.assertEqual(profiles[1]["exits"], ["T8", "T16", "sweep_wick_3r"])
        self.assertEqual(profiles[-2]["exits"], ["sweep_wick_3r"])
        self.assertNotIn("execution_policy", profiles[1])
        models = [prepare(p)["model"] for p in variants]
        self.assertEqual(len({m["modelsHash"] for m in models}), len(variants))
        self.assertEqual(models[1]["ruleHash"], models[2]["ruleHash"])
        self.assertNotEqual(models[0]["ruleHash"], models[1]["ruleHash"])
        for bad in (
            dict(timeframe="2h"),
            dict(technicalSearch={}),
            dict(technicalSearch={}, exitMode="sweep_wick_3r"),
            dict(riskRewardMultiple=3),
            dict(sweepExits="T4"),
            dict(observeV6B=1),
            dict(minClosedTrades=0),
            dict(minClosedTrades=True),
            dict(minClosedTrades=3.5),
        ):
            with self.assertRaises(ValueError):
                normalize_profile(dict(BASE, **bad))
        for key in ("observeV6B", "minClosedTrades", "sweepExits"):
            with self.assertRaises(ValueError):
                normalize_profile(dict(DEFAULT_PROFILE, **{key: 1}))

    def test_removed_signal_releases_capital(self):
        events = [event(0, False), event(1, True)]
        pair, results = trial(events)
        self.assertEqual(pair["new_entries"], 1)
        self.assertEqual(pair["v5_entries"], {"vetoed": 1})
        self.assertEqual(pair["v5"]["without_entry"], 1)
        self.assertEqual(pair["v6a"]["without_entry"], 0)
        for k, want in (("v5", "0"), ("v6a", "1")):
            (t,) = results[k]["trade_ledger"]
            self.assertEqual(t["event_id"], want)
            self.assertLess(D(t["net_usdt"]), 0)
            self.assertEqual(D(results[k]["final_equity"]), D(1000) + D(t["net_usdt"]))

    def test_threshold_equality_and_undefined_metrics(self):
        for limit in (None, 1, 2):
            pair, _ = trial([event(0, True)], limit)
            self.assertEqual(pair["v6a"]["outcome"], "INSUFFICIENT_SAMPLE" if limit == 2 else "FAIL")
        empty, _ = trial([], 1)
        self.assertIsNone(empty["v5"]["expectation_usdt"])
        self.assertIsNone(empty["v6a"]["profit_factor"])
        self.assertEqual(empty["v6a"]["outcome"], "INSUFFICIENT_SAMPLE")
        complete = dict(
            trades=1,
            trade_ledger=[dict(entry="100", stop="98", signed_quantity="2", exit_ms=1, net_usdt="8")],
            ledger_complete=True,
            profit_factor=None,
            max_drawdown_pct="0",
            outcome="PASS",
            reasons=[],
            data_issues=[],
            net_funding_usdt="0",
            final_equity="1008",
        )
        self.assertEqual(metrics(complete, BASE, 0, DAY)["expectation_r"], "2")

    def test_retention_ratio_of_sums_and_gate_reconciliation(self):
        self.assertIsNone(counts([])["srr"])
        self.assertEqual(retention([event(1, True)] * 3)["total"]["base"], 1)
        with self.assertRaises(ValueError):
            retention([dict(event(1, True), v5=False)])
        rows = []
        for symbol, events in [("A", [event(0, True)]), ("B", [event(i, False) for i in range(3)]), ("C", [])]:
            pair, _ = trial(events, 1)
            rows.append(
                dict(
                    symbol=symbol,
                    status="evaluated",
                    oos_first_bar_ms=0,
                    bars=96,
                    coverage={},
                    retention=retention(events),
                    pairs={exit_name(h): dict(pair) for h in V6_EXITS["all"]},
                )
            )
        rows.append(dict(symbol="D", status="unavailable", reason="missing_last"))
        results = report(rows, normalize_profile(dict(BASE, minClosedTrades=1)))
        self.assertEqual(results["retention"]["total"]["srr"], 0.25)
        dist = results["distribution"]["T8/v6a"]
        self.assertEqual(dist["histogram"]["0"], 2)
        self.assertEqual(dist["unavailable"], 1)
        self.assertEqual(set(dist["floors"]), {"5", "10", "20"})
        self.assertEqual(sum(s["eliminated"] for s in results["funnel"]), 12)
        self.assertEqual(results["funnel"][3]["eliminated"], 6)
        self.assertEqual(results["funnel"][-1]["remaining"], 0)
