"""One public V5 traversal, independent Factory books and one simulated wallet."""
from contextlib import closing
from copy import deepcopy
from decimal import Decimal
import gzip
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from research import stock_catalog as catalogs, stock_mixed, stock_universe as stocks
from research.targets import TargetIssue
from research.tests.test_stock_worker import (AT, CLOSE, END, ROOT, SAMPLE, STEP, SYMBOL, WALLET, bar, page,
                                              request, setup_factory, setup_monitor)
from research.tests.test_stock_universe import PAPER

TEXT = (ROOT / "docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt").read_text()
SHORT = ("/pesquisa Cripto + perpétuos de ações individuais. Fonte Bybit. Destino Paper Bybit. "
         "XRPUSDT e NVDAUSDT. Sweep V6-A. T8 e T16 temporais. 2 dias OOS. LAST 15m. "
         "2000 USDT por backtest independente, reinvestimento a 1×. "
         "Monitor Paper com alavancagem de 10× e 10 posições simultâneas. Margem por vaga. "
         "Entrada e saída a mercado. Spread máximo de 15 bps. Janela de entrada de 120 segundos.")


def observation(rows=None, at=AT):
    reply = dict(time=at, retCode=0, result=dict(category="linear", list=rows or SAMPLE["bybit"], nextPageCursor=""))
    return catalogs.capture("bybit", transport=lambda *_: reply, clock=lambda: at)


def seed(root):
    return catalogs.publish(root, observation(), reviews=SAMPLE["reviews"], events=SAMPLE.get("events", []))


def full_capture():
    from research.alg_runtime import quantinsight_root
    path = quantinsight_root() / "tests/fixtures/structure_flow/bybit_linear_20261218.json.gz"
    response = json.loads(gzip.decompress(path.read_bytes()))
    return catalogs.capture("bybit", transport=lambda *_: response, clock=lambda: response["time"] + 100)


class Mixed(TestCase):
    def test_system_mixed_public_cache_without_legacy_ledger(self):
        from hashlib import sha256
        from execution.system_market import market
        from monitor.wallets import command, db_path
        with TemporaryDirectory() as tmp, patch("execution.system_market.public", side_effect=AssertionError("offline")):
            root = Path(tmp)
            folder = root / "monitor"
            for i, name in enumerate(("first", PAPER["accountId"])):
                command(folder, dict(action="paper-create", walletId=name, requestId=str(uuid4()),
                                     expectedRevision=i, initialCapitalUsdt="2000"))
            seed(root)
            choice, = stocks.intent([SHORT.replace("XRPUSDT", "BTCUSDT")])
            u = stocks.resolve(root, choice, PAPER, AT)
            info = dict(mode="paper", wallet_id=PAPER["accountId"], venue="Bybit Linear", stockUniverse=u)
            (folder / "portfolio.json").write_bytes(catalogs.wire(info))
            revision = u["revision"]
            stock_path = folder / "stock_perpetuals" / (sha256(revision.encode()).hexdigest() + ".sqlite3")
            stock_path.parent.mkdir(exist_ok=True)
            for path, symbol, value in [(db_path(folder, "first"), "BTCUSDT", 10), (stock_path, SYMBOL, 20)]:
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE observed_bars(symbol, opened, payload, received)")
                    db.execute("INSERT INTO observed_bars VALUES(?,?,?,?)",
                               (symbol, END-STEP, json.dumps([END-STEP, value, value, value, value]), END))
            q = dict(scope="paper", view="bars", wallet=PAPER["accountId"], stockRevision=revision, source="bybit",
                     at=AT, since=END-STEP, end=END, minutes=15, replay=True)
            for symbol, value in (("BTCUSDT", 10), (SYMBOL, 20)):
                self.assertEqual(market(root, dict(q, symbol=symbol))["bars"], [[END-STEP, value, value, value, value]])
            with self.assertRaises(ValueError):
                market(root, dict(q, symbol="BTCUSDT", wallet="first"))
            self.assertFalse((folder / "paper.sqlite3").exists())

    def test_paper_initial_margin_and_wallet(self):
        from monitor.wallets import command
        from research.paper_terms import wallet_budget, check_paper_terms
        params = proposal(True)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            command(root / "monitor", dict(action="paper-create", walletId=WALLET, requestId=str(uuid4()),
                                            expectedRevision=0, initialCapitalUsdt="2000"))
            for text in (TEXT, TEXT.replace("200 USDT iniciais por vaga", "margem inicial por vaga de 200 USDT")
                              .replace("carteira Paper de 2000", "carteira Paper de 2.000")):
                check_paper_terms(text, [], params, {"maxLeverage":"10"})
                self.assertEqual(wallet_budget(root, WALLET, text, [], params), 2000)
            for invalid in (TEXT.replace("200 USDT iniciais", "201 USDT iniciais"),
                            TEXT.replace("carteira Paper de 2000", "carteira Paper de 3000")):
                with self.assertRaises(ValueError):
                    wallet_budget(root, WALLET, invalid, [], params)
            with self.assertRaises(ValueError):
                wallet_budget(root, WALLET, TEXT, [], dict(params, maxPositions=11))
            with self.assertRaises(ValueError):
                check_paper_terms(TEXT.replace("200 USDT iniciais", "200 USDT fixos"), [], params, None)
            self.assertEqual(wallet_budget(root, WALLET, TEXT, [], params), 2000)

    def test_joint_intent_and_boundaries(self):
        for text in (TEXT, "Perpétuos de ações e cripto", "Cripto + ações. Paper Bybit.",
                     "Perpétuos de criptoativos e ações. Fonte Bybit. Paper Bybit."):
            choice, = stocks.intent([text])
            self.assertEqual((choice["marketClass"], choice["source"], choice["filter"]), ("mixed","bybit","all"))
        for text in ("Cripto + ações. Paper BingX.", "Perpétuos de ações sem cripto.",
                     "Perpétuos de ações. Reuse os custos da campanha cripto.",
                     "Cripto sem perpétuos de ações.", "Exclua cripto e ações.",
                     "Cripto + perpétuos de ETFs.", "Cripto + ações. Fonte BingX."):
            with self.assertRaises(TargetIssue):
                stocks.intent([text])
        self.assertIsNone(stocks.intent(["Apenas cripto na Bybit."]))
        self.assertNotIn("marketClass", stocks.intent(["Perpétuos de ações. Paper Bybit."])[0])

    def test_mixed_capture_and_identity(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed(root)
            choice, = stocks.intent([SHORT.replace("XRPUSDT", "BTCUSDT")])
            u = stocks.resolve(root, choice, PAPER, AT)
            self.assertEqual(u["symbols"], ["BTCUSDT", SYMBOL])
            self.assertEqual(list(u["instruments"]), [SYMBOL])
            self.assertEqual(list(u["crypto"]), ["BTCUSDT"])
            self.assertEqual(u["exclusions"], {})
            stocks.verify(root, u, PAPER, AT)
            with self.assertRaises(ValueError):
                stocks.resolve(root, choice, dict(PAPER, venue="bybit"), AT)
            with self.assertRaises(ValueError):
                stocks.resolve(root, dict(choice, symbols=["BTCUSDT", "SPYUSDT"]), PAPER, AT)
            bad = deepcopy(u)
            bad["crypto"]["BTCUSDT"]["listingId"] += 1
            bad.pop("revision")
            with self.assertRaisesRegex(ValueError, "cripto"):
                stocks.verify(root, dict(bad, revision=catalogs.digest(bad)), PAPER, AT)
            changed = [dict(r, symbolId=98765) if r["symbol"] == "BTCUSDT" else r for r in SAMPLE["bybit"]]
            catalogs.publish(root, observation(changed, AT+1), reviews=SAMPLE["reviews"], events=SAMPLE.get("events", []))
            with self.assertRaisesRegex(ValueError, "BTCUSDT"):
                stocks.verify(root, u, PAPER, AT+1)
            incomplete = observation(at=AT+2)
            del incomplete["bybitPages"][0]["response"]["time"]
            catalogs.publish(root, incomplete, reviews=SAMPLE["reviews"])
            with self.assertRaisesRegex(ValueError, "V5"):
                stocks.resolve(root, choice, PAPER, AT+2)

    def test_automatic_bybit_full_traversal(self):
        captured = full_capture()
        at = captured["atMs"]
        later = at + catalogs.TTL - STEP
        refresh = observation(captured["rows"], later)
        changed = [dict(r, symbolId=888888) if r["symbol"] == SYMBOL else r for r in captured["rows"]]
        relisted = observation(changed, later+1)
        with TemporaryDirectory() as tmp, patch.object(catalogs, "capture", return_value=captured) as public:
            root = Path(tmp)
            catalogs.refresh_native(root, at, exchange="bybit", bootstrap=True)
            catalogs.refresh_native(root, at+100, exchange="bybit", bootstrap=True)
            public.assert_called_once_with("bybit")
            u = stocks.resolve(root, stocks.intent([TEXT])[0], PAPER, at)
            stocks.verify(root, u, PAPER, at)
            self.assertEqual(u["symbols"], sorted(set(u["crypto"]) | set(u["instruments"])))
            self.assertEqual(len(u["instruments"]), 254)
            self.assertIn("BTCUSDT", u["crypto"])
            self.assertIn(SYMBOL, u["instruments"])
            self.assertFalse({"SPYUSDT", "XAUUSDT", "AMZUUSDT"} & set(u["symbols"]))
            self.assertFalse(set(u["symbols"]) & u["exclusions"].keys())
            self.assertEqual(len(u["crypto"]), 508)
            self.assertIn("254 de 254 ações", stocks.preview(u, 180))
            self.assertEqual(u["instruments"][SYMBOL]["regularFromMs"], at)
            public.return_value = refresh
            catalogs.refresh_native(root, later, exchange="bybit")
            current = catalogs.load(root, "bybit", "mainnet", at=later)[0]
            self.assertEqual(current["listings"][SYMBOL]["regularFromMs"], at)
            self.assertEqual(current["listings"][SYMBOL]["revision"], u["instruments"][SYMBOL]["revision"])
            updated = catalogs.publish(root, relisted, automatic=True)
            self.assertEqual(updated["listings"][SYMBOL]["regularFromMs"], later+1)


def proposal(full):
    from research_profile import V6_PRESET
    params = dict(preset=V6_PRESET, oosDays=180 if full else 2, initialCapitalUsdt=2000, factoryCpuCores=2,
                  maxPositions=10, entryWindowSeconds=120, sweepExits="timed", observeV6B=False,
                  backtestSizing="available_equity", minProfitFactorExclusive=1.2,
                  paperExecution=dict(entryMode="market", exitMode="market", leverage=10,
                                      maxSpreadBps=15, positionSizing="margin_per_slot"))
    if full:
        params.update(drawdownComparison="lt", maxDrawdownPctInclusive=10, minClosedTrades=20,
                      whatIf=dict(tests=[dict(removeCount=1, mode="eliminatory", minProfitFactor=1.1, comparison="gt"),
                                         dict(removeCount=2, mode="informative"), dict(removeCount=3, mode="informative")]))
    return params


def history_page(route, **query):
    captured = page(route, **query)
    if route != "funding/history":
        first = END - 184 * 96 * STEP
        captured["response"]["result"]["list"] = [
            bar(((t-first)//STEP) % 576, t) for t in range(query["start"], query["end"]+1, STEP)][::-1]
    return captured


def pipeline(root, stage, scenario):
    if stage == "monitor":
        return monitor(root)
    campaign = setup_factory()
    from ops.control_state import ControlGate
    import market
    full = scenario == "mixed-180"
    short_stock = scenario == "mixed-short-stock"
    history = scenario == "mixed-history" or short_stock
    params = proposal(full or history)
    text = TEXT.replace("Todos os elegíveis da fonte", "Símbolos XRPUSDT, NVDAUSDT") if history else TEXT
    if full or short_stock:
        captured = full_capture()
        with patch.object(catalogs, "capture", return_value=captured) as public:
            request(root, text=text, proposal=params, at=captured["atMs"])
            public.assert_called_once_with("bybit")
    else:
        from research.tests.test_sweep_v6_pipeline import snapshot
        xrp = snapshot(AT).to_dict()["pages"][0]["response"]["result"]["list"][0]
        xrp.update(fundingInterval=480, symbolId=111)
        catalogs.publish(root, observation([*SAMPLE["bybit"], xrp]), reviews=SAMPLE["reviews"], events=SAMPLE.get("events", []))
        request(root, text=text if history else SHORT, proposal=params)
    profile = ControlGate(root).policy()["researchProfile"]
    assert profile["symbolUniverse"] == stock_mixed.MIXED
    assert all(profile[k] == v for k, v in params.items()), profile.keys()
    assert not profile.get("backtestLeverage") and "fixedQuoteUsdt" not in profile
    assert ControlGate(root).policy()["paperWalletId"] == WALLET
    if full:
        u = profile["stockUniverse"]
        assert len(u["crypto"]) == 508 and len(u["instruments"]) == 254
        from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
        wire = campaign.capture_catalog(root, None, None)
        description = campaign.campaign_profile(BybitUniverseSnapshot.from_dict(wire), profile)
        assert description["symbols"] == u["symbols"] and len(description["symbols"]) == 762
        print("Mixed profile", u["counts"], u["revision"], params)
        return
    with patch("market.page", side_effect=history_page if history else page):
        campaign.start_campaign(root, 2)
    report = market.load(root / "factory.json")
    rows = report["recent"]
    assert report["universe_total"] == 2 and "execution_policy" not in report["profile"]
    if short_stock:
        by_symbol = {r["symbol"]: r for r in rows}
        assert by_symbol[SYMBOL]["stockCoverage"]["status"] == "insufficient_sample"
        assert by_symbol["XRPUSDT"]["status"] == "evaluated"
        assert len(by_symbol["XRPUSDT"]["strategies"]) == 2
        # A resumed campaign must not reuse decisions after an archived capture changes.
        path = root / "campaigns" / report["campaign_id"] / "public_data" / "XRPUSDT.json.gz"
        path.write_bytes(path.read_bytes() + b".")
        with patch("market.page", side_effect=AssertionError("resume refetched")):
            try:
                campaign.start_campaign(root, 2)
            except ValueError as exc:
                assert "XRPUSDT" in str(exc), exc
            else:
                raise AssertionError("altered crypto data reused")
        return
    if history:
        for row in rows:
            assert row["status"] == "evaluated", (row["symbol"], row.get("reason"))
            assert len(row["strategies"]) == 2
            for s in row["strategies"]:
                print(row["symbol"], s["hold_bars"], s["outcome"], s["trades"], s.get("reasons"))
                assert s["ledger_complete"] and s["trades"] == 60 and s["outcome"] == "PASS"
                tests = s["whatIf"]["tests"]
                assert [r["removed"] for r in tests] == [1,2,3]
        return
    assert len(report["approved"]) == 4, [(r["symbol"],r["status"],r.get("reason"),
            [(s["outcome"], s.get("trades")) for s in r["strategies"]]) for r in rows]
    for row in rows:
        assert ("stockRoute" in row) == (row["symbol"] == SYMBOL)
        proof = market.load(root / "campaigns" / report["campaign_id"] / "evidence" / (row["symbol"]+".json.gz"))
        for s in row["strategies"]:
            ledger = proof["accounting"][s["strategy_id"]]
            assert Decimal(ledger["equity"][0]) == 2000
            assert s["paper_execution"]["leverage"] == 10
    with patch("market.page", side_effect=AssertionError("resume refetched")):
        campaign.start_campaign(root, 2)
    # The pool finishes in arbitrary order. Compare the candidates by identity.
    def indexed(document):
        return {r["strategy_id"]: r for r in document["approved"]}
    assert indexed(report) == indexed(market.load(root / "factory.json"))


def monitor(root):
    from research import stock_monitor
    paper = setup_monitor(root)
    import market
    from ops.control_state import ControlGate
    from wallets import db_path
    gate = ControlGate(root)
    report = json.loads((root / "factory.json").read_text())
    profile = report["profile"]["research_profile"]
    selected = profile["stockUniverse"]
    crypto = stock_mixed.snapshot(root, selected["sourcePin"])
    assert all(paper.approval(s, report["campaign_id"], profile) for s in report["approved"])
    for spec in report["approved"]:
        assert not paper.approval(dict(spec, cryptoRevision="bad"), report["campaign_id"], profile)

    def fetch(self, symbol, end, count):
        assert symbol in selected["symbols"] and self.minutes == 15
        rows = [bar(389+(t-CLOSE)//STEP, t) for t in range(end-count*STEP, end, STEP)]
        return dict(symbol=symbol, category="linear", list=rows), end, end, end

    def cycle(now):
        tick = dict(at=now, event=now, last="1403", mark="1403", bid="1402.99", ask="1403.01",
                    next_funding=END+32*STEP, bid_size="100", ask_size="100")
        with (patch("market.milliseconds", return_value=now), patch("paper.milliseconds", return_value=now),
              patch("paper.quote", return_value=tick), patch("market.CandleRequests.fetch", fetch)):
            return paper.cycle(db, feed, root, gate, WALLET)

    stock_feed = stock_monitor._feed_class(root, market.Feed)
    wallet = db_path(root / "monitor", WALLET)
    with (closing(sqlite3.connect(wallet)) as db, closing(paper.Feed(db)) as feed,
          closing(stock_feed(selected["revision"])) as equity, db, equity.db):
        feed.catalog = crypto
        for symbol, origin in ((SYMBOL, equity), ("XRPUSDT", feed)):
            origin.db.executemany("INSERT INTO observed_bars VALUES(?,?,?,?)",
                ((symbol, t, json.dumps(bar(i,t)), t+STEP)
                 for i,t in enumerate(range(CLOSE-389*STEP, CLOSE-STEP, STEP))))
        db.commit()
        equity.db.commit()
        first = cycle(AT)
        assert not first["errors"] and first["initial_balance_usdt"] == 2000, first["errors"]
        assert first["approved_count"] == 4 and not first["positions"]
        for _ in range(8):
            result = cycle(CLOSE+100)
            if len(result["observations"]) == 4:
                break
        assert not result["errors"], result["errors"]
        assert len(result["observations"]) == 4
        positions = {p["symbol"]: p for p in result["positions"]}
        assert positions.keys() == set(selected["symbols"]), [(o["symbol"],o.get("paper_entry_reason"))
                                                              for o in result["observations"]]
        for symbol, position in positions.items():
            assert Decimal(position["leverage"]) == 10
            assert 130 < Decimal(position["margin_usdt"]) <= 200
            assert ("stockTimer" in position) == (symbol == SYMBOL)
            obs = [r for r in result["observations"] if r["symbol"] == symbol]
            assert len(obs) == 2 and obs[0]["entry_receipt_id"] == obs[1]["entry_receipt_id"]
            assert db.execute("SELECT DISTINCT symbol FROM observed_bars").fetchall() == [("XRPUSDT",)]
            assert equity.db.execute("SELECT DISTINCT symbol FROM observed_bars").fetchall() == [(SYMBOL,)]
        assert len(result["fills"]) == 2
        # One slot remains when nine are already committed, regardless of their class.
        state = paper.ledger(db)
        state["pending_entries"] = {str(i): dict(reserved="200") for i in range(7)}
        next_spec = next(iter(state["positions"].values()))["spec"]
        free = paper.paper_orders.capacity(state, next_spec, paper.marked_equity(state))
        assert 0 < free <= 200
        state["pending_entries"]["last"] = dict(reserved="180")
        for symbol in positions:
            candidate = dict(state["positions"][symbol]["spec"], symbol="NEWUSDT")
            receipt = dict(side="long", receipts={"long": {"id": "synthetic"}})
            assert paper.paper_orders.admit(db, state, candidate, receipt, {}, 2000, None, None, None) == "position_limit_reached"
        assert db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone() == (0,)
        print("Paper", {symbol:p["margin_usdt"] for symbol,p in positions.items()})
    with closing(sqlite3.connect(wallet)) as db, closing(paper.Feed(db)) as feed:
        feed.catalog = crypto
        resumed = cycle(CLOSE+200)
        assert not resumed["errors"], resumed["errors"]
        assert resumed["fills"] == result["fills"] and resumed["observations"] == result["observations"]
