"""Real worker imports and account-scoped storage, with offline catalogs and synthetic prices."""
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = json.loads((Path(os.environ.get("QUANTINSIGHT_ROOT", ROOT.parent / "quantinsight-lite")) / "tests/fixtures/stock_perpetuals.json").read_text())
STEP = 900_000
DAY = 96 * STEP
AT = SAMPLE["atMs"]
END = AT // DAY * DAY
FIRST = END - 6 * DAY
SYMBOL = "NVDAUSDT"
WALLET = "00-paper-wallet"
CLOSE = (AT // STEP + 1) * STEP


def bar(i, timestamp):
    # The same pivot shape as test_sweep_v6_pipeline, scaled to the exchange tick.
    op = D(1400) + D(".01") * i
    high, low, close = op + 15, op - 3, op
    if i in (360, 456):
        high, low, close = map(D, ("1410", "1370", "1390"))
    if i in (388, 484):
        high, low, close = map(D, ("1420", "1366", "1403"))
    if 397 <= i <= 405:
        op, high, low, close = map(D, ("1450", "1455", "1445", "1450"))
    return list(map(str, (timestamp, op, high, low, close, 20, 20 * close)))


def page(route, **query):
    if route == "funding/history":
        span = 32 * STEP
        first = (query["startTime"] + span - 1) // span * span
        items = [dict(symbol=query["symbol"], fundingRate="0.0001", fundingRateTimestamp=str(t))
                 for t in range(first, query["endTime"] + 1, span)]
    elif str(query["interval"]) == "1":
        # No intrabar sample. Use the worker's declared 15m LAST fallback.
        items = []
    else:
        items = [bar((t-FIRST)//STEP, t) for t in range(query["start"], query["end"] + 1, STEP)][::-1]
    return dict(kind="recorded_bybit_rest_response", received_at_ms=AT,
                url="https://api.bybit.com/v5/market/" + route + "?" + urlencode(dict(category="linear", **query)),
                response=dict(retCode=0, time=AT, result=dict(symbol=query["symbol"], category="linear", list=items)))


def setup_factory():
    from research import stock_worker, sweep_factory, worker
    stock_worker.install_profile()
    import campaign
    sweep_factory.install(campaign)
    worker.install_paper_default(campaign)
    stock_worker.install_factory(campaign)
    return campaign


def request(root, scenario="sweep", *, bingx_symbol=None, tradfi=None, at=AT, proposal=None, text=None):
    from research import journal, mcp, service, stock_universe
    from research.controller import Controller
    from research.scoped_control import load_control
    from research_profile import V6_PRESET
    from monitor.wallets import command
    runtime = Path(os.environ["SYFRA_STRATEGY_RUNTIME_DIR"])
    control = load_control(runtime)
    command(root / "monitor", dict(action="paper-create", walletId=WALLET, requestId=str(uuid4()),
                                   expectedRevision=0, initialCapitalUsdt=str((proposal or {}).get("initialCapitalUsdt", 200))))
    body = dict(requestId=str(uuid4()), expectedRevision=0, target=dict(venue="paper",accountId=WALLET),
                text="/pesquisa Perpétuos de ações individuais da Bybit. NVDAUSDT em LAST 15m. "
                     "Somente Sweep V6-A. T8 com TP de 15% de ROI bruto pelo LAST e T16 temporal. "
                     "2 dias OOS. 200 USDT por backtest independente, reinvestimento a 1×. Paper Bybit. Uma posição simultânea.")
    if scenario == "all":
        body["text"] = body["text"].replace("Perpétuos", "Todos os perpétuos").replace("NVDAUSDT em ", "Em ")
    elif scenario == "cross":
        body["text"] = body["text"].replace("NVDAUSDT em ", "ANTUSDT e NVDAUSDT em ").replace(
            "Paper Bybit.", "Simule a execução na BingX em Paper. Não envie ordens reais.")
    elif scenario == "native":
        body["text"] = ("/pesquisa Perpétuos de ações individuais da Bybit. NVDAUSDT em LAST 15m. "
                        "Full Mining com EMA 5 e RSI 7 nativos do AlgoMaker. Apenas LONG acima da EMA quando "
                        "RSI cruza 50 para cima. Saída quando cruza 50 para baixo. PF > 1. "
                        "Um dia de treino e duas validações cronológicas de um dia. Um dia OOS. Paper Bybit.")
    elif scenario == "occ":
        body["text"] = ("/pesquisa Perpétuos de ações individuais da Bybit. NVDAUSDT em LAST 15m. "
                        "OCC EMA V1 com EMA 3 e 5. LONG e SHORT, saída e inversão por sinal contrário. "
                        "2 dias UTC fora da amostra, drawdown máximo de 35%. Paper Bybit.")
    if bingx_symbol:
        body["text"] = body["text"].replace("Bybit", "BingX").replace(SYMBOL, bingx_symbol)
    if tradfi:
        body["text"] = body["text"].replace(
            "Perpétuos de ações individuais da Bybit. NVDAUSDT", tradfi).replace("Paper Bybit", "Paper BingX")
    if text:
        body["text"] = text
    called = []

    def controller(verb, packet=None):
        if verb in ("prepare", "grammar"):
            return Controller(root, runtime)(verb, packet)
        if verb == "research":
            packet = stock_universe.compact(root, packet)
        return control.dispatch(root, verb, packet, manager=lambda: None, ensure=lambda _, role: called.append(role))

    @contextmanager
    def endpoint(schema, send, explore, require_motor):
        yield lambda packet: mcp.invoke(packet, schema, send, explore), None

    def interpreter(manifest, row, transport, token):
        params = dict(preset=V6_PRESET, oosDays=2, initialCapitalUsdt=200, factoryCpuCores=1, maxPositions=1,
                      sweepExits="timed", paperExecution=dict(entryMode="market", exitMode="market", leverage=1,
                                                             maxSpreadBps=15, positionSizing="margin_per_slot"))
        if scenario == "native":
            from research.tests.test_composition import combined
            params = dict(combined(), minProfitFactorExclusive=1, factoryCpuCores=1,
                          symbols=[bingx_symbol or SYMBOL])
            assert params["preset"] == manifest["nativeComposition"]["preset"]
        elif scenario == "occ":
            from research_profile import OCC_PRESET
            params = dict(preset=OCC_PRESET, strategyParameters={"ema_period": [3, 5]}, factoryCpuCores=1,
                          symbols=[bingx_symbol], oosDays=2, maxDrawdownPctInclusive=35)
        if proposal:
            params = proposal
        result = transport(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(
            name=mcp.NAME, arguments=dict(profile=params, explicitFields=list(params)))))["result"]
        assert not result["isError"], result
        return {"outcome": "tool_called"}

    with (patch.object(service, "endpoint", endpoint), patch("research.journal.datetime", wraps=datetime) as clock,
          patch.object(stock_universe, "now_ms", return_value=at),
          patch.object(control, "datetime", wraps=datetime) as now,
          patch("ops.control_state.time.time_ns", return_value=at * 1_000_000)):
        clock.now.return_value = now.now.return_value = datetime.fromtimestamp(at/1000, UTC)
        submitted = journal.submit(root, body)
        preview = service.interpret(root, body["requestId"], submitted["version"], controller, interpreter)
        assert preview["status"] == "clarification" and "confirmo" in preview["message"] and not called, preview["message"]
        confirm = dict(body, version=preview["version"], answer="confirmo")
        del confirm["target"]
        submitted = journal.submit(root, confirm)
        service.interpret(root, body["requestId"], submitted["version"], controller, interpreter)
        record = service.read_request(root, body["requestId"], controller)
        assert record["status"] == "accepted" and called == ["control"], (record["message"], called)
    return record


def native_bar(t):
    from research.tests.test_composition import price
    from research.tests.test_occ_pipeline import candle
    i = (t-END)//STEP
    return candle(t,price(i),price(i+1))


def native_page(route, **query):
    data = page(route, **query)
    if route != "funding/history":
        for row in data["response"]["result"]["list"]:
            row[:] = native_bar(int(row[0]))
    return data


def full_catalog(root):
    """Exercise the command-size boundary without starting the price collector."""
    import gzip
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from research import stock_catalog, stock_universe
    campaign = setup_factory()
    from ops.control_state import ControlGate
    fixture = Path(os.environ["QUANTINSIGHT_ROOT"]) / "tests/fixtures/structure_flow/bybit_linear_20261218.json.gz"
    full = json.loads(gzip.decompress(fixture.read_bytes()))
    sample = dict(SAMPLE, bybit=full["result"]["list"], reviews=deepcopy(SAMPLE["reviews"]))
    # Future maintenance windows are synthetic. Only their serialized size
    # matters. Keep the captured issuer, listing ID and native ticker intact.
    catalog = stock_catalog.import_sample(root/"reference", sample)["bybit"]
    for symbol, listing in catalog["listings"].items():
        if listing["reviewed"]:
            continue
        windows = [dict(startMs=AT+i*DAY, endMs=AT+i*DAY+STEP, state="maintenance", publishedAtMs=AT)
                   for i in range(1, 7)]
        sample["reviews"].append(dict(
            exchange="bybit", environment="mainnet", symbol=symbol, listingId=listing["listingId"],
            kind="individual_stock", underlyingTicker=listing["underlyingTicker"], source="synthetic-envelope-test",
            reviewedAtMs=AT, validFromMs=listing["validFromMs"], validUntilMs=None, simulated=True,
            underlyingId="synthetic:listing:"+listing["listingId"], issuer=listing["issuer"], shareClass="common",
            referenceMarket="XNAS", unitsPerContract="1", priceFactor="1",
            calendar=dict(mode="continuous", publishedAtMs=listing["launchTimeMs"], windows=windows)))
    stress = stock_catalog.import_sample(root, sample)["bybit"]
    request(root, "all")
    profile = ControlGate(root).policy()["researchProfile"]
    expanded = campaign.campaign_profile(BybitUniverseSnapshot.from_dict(stress), profile)
    assert set(expanded["symbols"]) == set(catalog["listings"])
    large = len(stock_catalog.wire(profile))
    compact = len(stock_catalog.wire(stock_universe.compact(root, dict(profile=profile))))
    assert large > 1024*1024 and compact < 8192
    print("Catalog", catalog["listedCount"], catalog["stockCount"], len(expanded["symbols"]),
          "profile bytes", large, "compact", compact, "worker", expanded["stockWorker"])


def native_factory(root):
    campaign = setup_factory()
    import market
    from research.stock_catalog import import_sample
    import_sample(root, SAMPLE)
    record = request(root, "native")
    with patch("market.page", side_effect=native_page):
        campaign.start_campaign(root, 1)
    report = market.load(root / "factory.json")
    assert report["profile"]["model"] == record["receipt"]["model"]
    assert report["status"] == "completed" and report["approved_count"] == 1, report["recent"][0].get("reason")
    item, = report["approved"]
    assert item["source"] == "AlgoMaker.native@1" and item["native_strategy"] == record["profile"]["nativeStrategy"]
    assert item["pulse_count"] == 14 and item["trades"] == 7 and item["ledger_complete"]
    assert item["stockCoverage"]["trainingBars"] == 288 and item["stockCoverage"]["warmupBars"] == 40
    assert report["mining"]["totals"]["executed"] == 1
    print("Native EMA/RSI", item["pulse_count"], "pulses", item["trades"], "trades", item["signal_hash"])


def factory(root, scenario="sweep"):
    campaign = setup_factory()
    import market
    from research.stock_catalog import import_sample
    from research_profile import normalize_profile, campaign_id, FIXED
    from ops.control_state import ControlGate
    catalogs = import_sample(root, SAMPLE)
    request(root, scenario)
    profile = ControlGate(root).policy()["researchProfile"]
    assert profile["stockUniverse"]["sourceRevision"] == catalogs["bybit"]["revision"]
    assert profile["symbolUniverse"] == "stock_perpetuals"
    assert profile["backtestSizing"] == "available_equity" and profile["initialCapitalUsdt"] == 200
    assert profile["exitPolicy"]["variants"]["t8"]["takeProfit"]["roiPct"] == 15
    crypto = {k:v for k,v in profile.items() if k != "stockUniverse"}
    crypto["symbolUniverse"] = FIXED["symbolUniverse"]
    assert normalize_profile(crypto) == crypto
    assert campaign_id("f"*64, crypto) != campaign_id("f"*64, profile)
    with patch("market.page", side_effect=page):
        campaign.start_campaign(root, 1)
    report = market.load(root / "factory.json")
    assert report["status"] == "completed", report["recent"][0].get("reason")
    expected = (set(catalogs["bybit"]["listings"]) if scenario == "all" else
                {SYMBOL, "ANTUSDT"} if scenario == "cross" else {SYMBOL})
    assert report["universe_total"] == len(expected) and "execution_policy" not in report["profile"]
    assert {r["symbol"] for r in report["recent"]} == set(report["profile"]["stockCoverage"]) == expected
    row = next(r for r in report["recent"] if r["symbol"] == SYMBOL)
    if scenario == "cross":
        assert {item["stockRoute"]["mapping"]["symbol"] for item in report["recent"]} == {
            "NCSKANTHROPIC2USD-USDT", "NCSKNVDA2USD-USDT"}
        assert profile["stockUniverse"]["destination"] == "bingx" and profile["stockUniverse"]["replayGap"]
    assert row["status"] == "evaluated", row.get("reason")
    proof = report["profile"]["stockCoverage"][SYMBOL]
    assert proof["validBars"] == 192 and proof["warmupBars"] == 384 and proof["requestedDays"] == 2
    folder = root / "campaigns" / report["campaign_id"]
    evidence = market.load(folder / "evidence" / (SYMBOL + ".json.gz"))
    assert set(evidence["accounting"]) == {r["strategy_id"] for r in row["strategies"]}
    decisions = [d for d in evidence["decisions"] if d["v6a"]]
    assert len(row["strategies"]) == 2 and decisions
    for result in row["strategies"]:
        ledger = evidence["accounting"][result["strategy_id"]]
        assert ledger["trade_ledger"][0]["event_id"] == decisions[0]["event_id"]
        assert D(ledger["equity"][0]) == 200 and result["ledger_complete"]
    assert len([r for r in report["approved"] if r["symbol"] == SYMBOL]) == 2
    with patch("market.page", side_effect=AssertionError("resume refetched")):
        campaign.start_campaign(root, 1)
    assert market.load(root / "factory.json")["approved"] == report["approved"]
    print("Factory", scenario, report["campaign_id"], sorted(expected), "signals", len(decisions), proof)
    if scenario == "sweep":
        boundaries(root, profile)


def boundaries(root, base):
    import campaign
    import market
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from research import stock_catalog, stock_replay, stock_universe

    def run(label, sample=SAMPLE, pages=page, symbol=SYMBOL, days=2, **changes):
        home = root / "cases" / label
        catalog = stock_catalog.import_sample(home, sample, sources=("bybit",))["bybit"]
        choice = dict(source="bybit", destination="bingx", filter="list", symbols=[symbol])
        universe = stock_universe.resolve(home, choice, dict(venue="paper", accountId=WALLET), AT)
        assert universe["unmapped"][symbol] and not universe["mappings"]
        profile = dict(base, stockUniverse=universe, oosDays=days, runId=str(uuid4()), **changes)
        description = campaign.campaign_profile(BybitUniverseSnapshot.from_dict(catalog), profile)
        folder = home / "campaigns" / description["campaign_id"]
        market.save(folder / "catalog.json.gz", catalog)
        with patch("market.page", side_effect=pages):
            row = stock_replay.run(home, symbol, description, folder)
        evidence = folder / "evidence" / (symbol + ".json.gz")
        if row["status"] == "evaluated":
            row["evidence"] = market.load(evidence)
        else:
            assert not row["strategies"] and not evidence.exists()
        return row

    def missing(route, **query):
        data = page(route, **query)
        rows = data["response"]["result"]["list"]
        if route != "funding/history":
            rows[:] = [r for r in rows if not 392 <= (int(r[0])-FIRST)//STEP < 395]
        return data

    sample = deepcopy(SAMPLE)
    review = next(r for r in sample["reviews"] if r["symbol"] == SYMBOL)
    review["calendar"]["windows"] = [dict(startMs=FIRST+392*STEP, endMs=FIRST+395*STEP,
                                           state="maintenance", publishedAtMs=FIRST)]
    pause = run("pause", sample, missing)
    assert pause["stockCoverage"]["sessions"] == 2 and pause["stockCoverage"]["validBars"] == 189
    assert len(pause["evidence"]["segments"]) == 2
    for item in pause["strategies"]:
        book = pause["evidence"]["accounting"][item["strategy_id"]]
        trade = book["trade_ledger"][0]
        assert trade["exit_ms"] == trade["entry_ms"] + (item["hold_bars"]+3)*STEP
    failure = run("gap", pages=missing)
    assert failure["reason"] == "stock_gap" and len(failure["stockCoverage"]["gapOpenMs"]) == 3
    brief = run("short", symbol="ANTUSDT", days=180)
    evidence = brief["stockCoverage"]
    assert brief["reason"] == "stock_insufficient_sample" and evidence["requestedDays"] == 180
    assert evidence["warmupBars"] == 0 and 0 < evidence["validBars"] < 180 * 96
    print("ANTUSDT", evidence)

    def missing_funding(route, **query):
        data = page(route, **query)
        if route == "funding/history":
            data["response"]["result"]["list"] = []
        return data

    assert run("funding", pages=missing_funding)["reason"] == "stock_missing_funding"
    sample = deepcopy(SAMPLE)
    sample["events"].append(dict(exchange="bybit", environment="mainnet", listingId=review["listingId"],
                                 id="offline-event", kind="split", effectiveAtMs=FIRST+400*STEP,
                                 publishedAtMs=FIRST, factor="2", source="offline-split-test", continuity=False))
    assert run("split", sample)["reason"] == "stock_discontinuity_requires_new_warmup"
    # A checkpoint with a changed capture must not restore the old approval.
    report = market.load(root / "factory.json")
    path = root / "campaigns" / report["campaign_id"] / "public_data" / (SYMBOL + ".json.gz")
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"x")
        try:
            campaign.start_campaign(root, 1)
        except ValueError as exc:
            assert "captura de ações" in str(exc), exc
        else:
            raise AssertionError("changed source was silently accepted")
    finally:
        path.write_bytes(original)


def setup_monitor(root):
    from research import leverage_worker, stock_worker
    stock_worker.install_profile()
    import paper
    stock_worker.install_monitor(paper, root)
    leverage_worker.install_monitor(paper, root)
    return paper


def native_monitor(root):
    paper = setup_monitor(root)
    import market
    from research.stock_monitor import _feed_class
    from ops.control_state import ControlGate
    from native_signal import evaluate_signal
    from position_policy import target
    from occ_signal import candle_frame
    gate = ControlGate(root)
    report = json.loads((root / "factory.json").read_text())
    profile = report["profile"]["research_profile"]
    spec, = report["approved"]
    assert paper.approval(spec, report["campaign_id"], profile)
    stock_feed = _feed_class(root, market.Feed)
    with closing(stock_feed(profile["stockUniverse"]["revision"])) as seed, seed.db:
        seed.db.executemany(f"INSERT INTO {seed.native_history.table} VALUES (?,?,?,?)",
                            ((SYMBOL, t, json.dumps(native_bar(t)), t + STEP + 1)
                             for t in range(END, END+48*STEP, STEP)))

    def cycle(at):
        price = D(native_bar(at//STEP*STEP-STEP)[4])
        tick = dict(at=at, event=at, last=str(price), mark=str(price), bid=str(price-D(".01")),
                    ask=str(price+D(".01")), next_funding=END+64*STEP, bid_size="100", ask_size="100")
        with (patch("market.milliseconds", return_value=at), patch("paper.milliseconds", return_value=at),
              patch("paper.quote", return_value=tick), patch("market.public", side_effect=AssertionError)):
            result = paper.cycle(db, feed, root, gate, WALLET)
            assert not result["errors"], result["errors"]
            return result

    # Keep refreshed contract observations separate from the historical pin.
    from research.stock_catalog import import_sample
    db_path = root / "isolated.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, closing(paper.Feed(db)) as feed:
        assert cycle(AT)["approved_count"] == 1
        for i in range((CLOSE-END)//STEP, 49):
            at = END+i*STEP+1000
            if i % 6 == 0:
                import_sample(root, dict(SAMPLE, atMs=at-1))
            report = cycle(at)
        assert len(report["fills"]) >= 2, [r.get("reversal_reason") for r in report["observations"]]
        assert all(f["stockRoute"] == spec["stockRoute"] for f in report["fills"])
        assert db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone() == (0,)
        originals = [json.loads(x) for x, in db.execute("SELECT original FROM live_signals.decisions")]
        assert originals and all(x["stockRoute"] == spec["stockRoute"] for x in originals)
        # The historical evaluator must identify exactly the same post-cut
        # predicates and transitions as the incremental, wallet-bound reader.
        start = CLOSE-STEP
        first = start - spec["warmup_bars"]*STEP
        end = END + 48*STEP
        frame = candle_frame([native_bar(t) for t in range(first, end, STEP)], first, end, at)
        model, pulses = evaluate_signal(SYMBOL, spec["strategy_parameters"], frame, start, profile)
        assert model.model_dump(mode="json") == spec["strategy_def"]
        position, prior = "flat", []
        for stamp, (predicates, event) in pulses.items():
            if target(predicates, position):
                prior.append((stamp+STEP, event))
                position = "long" if position == "flat" else "flat"
        assert prior == sorted((r["bar_end"], r["entry_receipt_id"]) for r in originals)
    with closing(sqlite3.connect(db_path)) as db, closing(paper.Feed(db)) as feed:
        assert cycle(at+1)["fills"] == report["fills"]
    print("Native Monitor", len(originals), "signals", len(report["fills"]), "fills")


def monitor(root):
    from research import stock_monitor
    paper = setup_monitor(root)
    import market
    from ops.control_state import ControlGate
    gate = ControlGate(root)
    report = json.loads((root / "factory.json").read_text())
    profile = report["profile"]["research_profile"]
    cross = profile["stockUniverse"]["destination"] == "bingx"
    approved = [s for s in report["approved"] if s["symbol"] == SYMBOL]
    spec = dict(approved[0], entry_window_seconds=30, max_positions=profile["maxPositions"])
    assert all(paper.approval(s, report["campaign_id"], profile) for s in report["approved"])
    assert not paper.approval(dict(spec, stockRoute={}), report["campaign_id"], profile)

    def fetch(self, symbol, end, count):
        assert symbol in profile["stockUniverse"]["symbols"] and self.minutes == 15
        times = range(end-count*STEP, end, STEP)
        rows = [bar(389+(t-CLOSE)//STEP, t) for t in times]
        return dict(symbol=symbol, category="linear", list=rows), end, end, end

    def cycle(now):
        tick = dict(at=now, event=now, last="1403", mark="1403", bid="1402.99", ask="1403.01",
                    next_funding=END+32*STEP, bid_size="100", ask_size="100")
        with (patch("market.milliseconds", return_value=now), patch("paper.milliseconds", return_value=now),
              patch("paper.quote", return_value=tick), patch("market.CandleRequests.fetch", fetch)):
            return paper.cycle(db, feed, root, gate, WALLET)

    # Seed the known history as observed on each close. A single historical
    # download on the signal bar could not prove opening pivot availability.
    stock_feed = stock_monitor._feed_class(root, market.Feed)
    with closing(stock_feed(profile["stockUniverse"]["revision"])) as startup, startup.db:
        startup.db.executemany("INSERT INTO observed_bars VALUES(?,?,?,?)",
                                ((symbol, t, json.dumps(bar(i, t)), t + STEP)
                                 for symbol in profile["stockUniverse"]["symbols"]
                                 for i, t in enumerate(range(CLOSE-389*STEP, CLOSE-STEP, STEP))))
    db_path = root / "isolated.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, closing(paper.Feed(db)) as feed:
        first = cycle(AT)
        assert not first["errors"], first["errors"]
        assert not first["positions"] and first["approved_count"] == report["approved_count"]
        for _ in range(6):
            result = cycle(CLOSE+100)
            if len(result["observations"]) == report["approved_count"]:
                break
        assert not result["errors"], result["errors"]
        rows = [r for r in result["observations"] if r["symbol"] == SYMBOL]
        assert len(rows) == 2 and rows[0]["entry_receipt_id"] == rows[1]["entry_receipt_id"], rows
        if cross:
            assert not result["positions"] and not result["fills"]
            assert all(r["paper_entry_reason"] == "stock_requires_native_destination_book" for r in rows)
        else:
            assert len(result["positions"]) == 1, [r.get("paper_entry_reason") for r in rows]
        copies = db.execute("SELECT value FROM entry_decisions WHERE symbol=?", (SYMBOL,)).fetchall()
        assert len(copies) == 1
        signal = json.loads(copies[0][0])
        assert signal["stockRoute"] == spec["stockRoute"] and signal["side"] == "long"
        assert db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone() == (0,)
        from execution.tests.test_stock_orders import exercise_monitor_receipt
        exercise_monitor_receipt(root, spec, signal)
    with closing(sqlite3.connect(db_path)) as db, closing(paper.Feed(db)) as feed:
        resumed = cycle(CLOSE+300)
        assert not resumed["errors"], resumed["errors"]
        assert resumed["fills"] == result["fills"] and resumed["observations"] == result["observations"]
    if not cross:
        from research.stock_catalog import import_sample
        # A schedule update leaves the native ID and scale untouched. Changes
        # bar counting and postpones the fill, preserving the old lot identity.
        count = result["positions"][0]["stockTimer"]["bars"]
        due = CLOSE + (count+3)*STEP
        sample = deepcopy(SAMPLE)
        review = next(r for r in sample["reviews"] if r["symbol"] == SYMBOL)
        review["calendar"]["windows"] = [
            dict(startMs=CLOSE+2*STEP, endMs=CLOSE+5*STEP, state="maintenance", publishedAtMs=CLOSE+1_000),
            dict(startMs=due, endMs=due+2*STEP, state="closed", publishedAtMs=CLOSE+1_000)]
        import_sample(root, dict(sample, atMs=due+10))
        with closing(stock_feed(profile["stockUniverse"]["revision"])) as seed, seed.db:
            seed.db.executemany("INSERT INTO observed_bars VALUES(?,?,?,?)",
                                ((SYMBOL, t, json.dumps(bar(i,t)), t+STEP)
                                 for i,t in enumerate(range(CLOSE, due, STEP)) if not 2 <= i < 5))
        with closing(sqlite3.connect(db_path)) as db, closing(paper.Feed(db)) as feed:
            waiting = cycle(due+20)
            saved, = waiting["positions"]
            assert saved.get("stockExitPending") and saved["stockTimer"]["dueMs"] == due, (
                waiting["errors"], saved["stockTimer"], saved.get("stockSession"))
        with closing(sqlite3.connect(db_path)) as db, closing(paper.Feed(db)) as feed:
            released = cycle(due+2*STEP+50)
            assert not released["positions"], released["errors"]
            close, = [f for f in released["fills"] if f["action"] == "close"]
            assert close["at_ms"] == due+2*STEP+50 and close["stockRoute"] == spec["stockRoute"]
            trade, = db.execute("SELECT value FROM trades").fetchone()
            assert json.loads(trade)["stockRoute"] == spec["stockRoute"]
    print("Monitor", signal["side"], signal["entry_receipt_id"], len(rows), "variants")


class StockWorker(TestCase):
    def test_mixed_factory_and_monitor(self):
        self.pipeline("mixed")

    def test_mixed_requested_profile(self):
        self.pipeline("mixed-180", ("factory",))

    def test_mixed_history_whatif(self):
        self.pipeline("mixed-history")

    def test_mixed_short_stock_history_keeps_crypto(self):
        self.pipeline("mixed-short-stock", ("factory",))

    def test_bingx_factory_and_monitor(self):
        self.pipeline("bingx")

    def test_bingx_native_factory_and_monitor(self):
        self.pipeline("bingx-native")

    def test_bingx_declared_factory_and_monitor(self):
        self.pipeline("bingx-occ")

    def test_bingx_tradfi_catalog(self):
        self.pipeline("bingx-tradfi", ("factory",))

    def test_stock_factory_and_monitor(self):
        self.pipeline("sweep")

    def test_native_factory_and_monitor(self):
        self.pipeline("native")

    def test_all_factory(self):
        self.pipeline("all", ("factory",))

    def test_complete_catalog_and_large_profile(self):
        self.pipeline("full", ("factory",))

    def test_all_and_cross_venue_factory(self):
        self.pipeline("cross")

    def test_crypto_before_and_after_stock_adapters(self):
        self.pipeline("crypto", ("factory-base", "monitor-base", "factory", "monitor"))

    def pipeline(self, scenario, stages=("factory", "monitor")):
        from research.databank import motor_python
        from research.alg_runtime import WORKER, quantinsight_root
        motor = motor_python()
        deps = os.getenv("QI_EXTRA_PACKAGES", str(Path.home() / "Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"))
        with TemporaryDirectory() as tmp:
            for stage in stages:
                paths = [quantinsight_root() / "src", WORKER / stage.split("-")[0], ROOT, WORKER, deps]
                env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, paths)), OPENBLAS_NUM_THREADS="1",
                           OMP_NUM_THREADS="1", SYFRA_STRATEGY_RUNTIME_DIR=str(WORKER),
                           SYFRA_CAMPAIGN_SCOPE="paper", SYFRA_EXECUTION_DIR=str(Path(tmp)/"unused"))
                proc = subprocess.run([motor, "-B", __file__, stage, tmp, scenario], env=env, cwd=ROOT, text=True,
                                      capture_output=True, timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stdout+proc.stderr)
                if proc.stdout.strip():
                    print(proc.stdout.strip())


if __name__ == "__main__":
    import quantinsight
    assert Path(quantinsight.__file__).resolve().is_relative_to(Path(os.environ["QUANTINSIGHT_ROOT"]) / "src")
    with patch("socket.socket.connect", side_effect=AssertionError("offline")):
        stage, root, scenario = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
        if scenario.startswith("mixed"):
            from research.tests.test_stock_mixed import pipeline
            pipeline(root, stage, scenario)
        elif scenario == "crypto":
            from research.tests.test_stock_worker_parity import compare
            compare(root, stage)
        elif scenario in ("bingx", "bingx-native", "bingx-occ"):
            from research.tests.test_stock_worker_bingx import pipeline
            pipeline(root, stage, scenario.removeprefix("bingx-") if scenario != "bingx" else "")
        elif scenario == "bingx-tradfi":
            from research.tests.test_stock_worker_bingx import tradfi
            tradfi(root)
        elif scenario == "full":
            full_catalog(root)
        elif scenario == "native":
            (native_factory if stage == "factory" else native_monitor)(root)
        elif stage == "factory":
            factory(root, scenario)
        else:
            monitor(root)
