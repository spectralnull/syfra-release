"""BingX native transport, closed LAST → independent OOS → Paper Monitor, no network."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal as D
from functools import partial
import json
import sqlite3
from uuid import uuid4
from unittest.mock import patch
from urllib.parse import urlsplit

from .test_stock_worker import (AT, CLOSE, DAY, END, FIRST, SAMPLE, STEP, WALLET,
                                bar, native_bar, request, setup_factory, setup_monitor)

SYMBOL = "NCSKNVDA2USD-USDT"


def sample(at=AT, *, pauses=()):
    fixture = dict(deepcopy(SAMPLE), atMs=at)
    schedule = next(s for s in fixture["schedules"] if s["symbol"] == SYMBOL)
    # Keep actual IDs and contract filters, pin a synthetic calendar known
    # before formation, with explicit closed sessions and no inferred history.
    begin = FIRST-DAY
    sessions = []
    for first, until in pauses:
        sessions.append(dict(startTime=begin, endTime=first, type="REGULAR"))
        sessions.append(dict(startTime=first, endTime=until, type="NO_TRADING"))
        begin = until
    sessions.append(dict(startTime=begin, endTime=END+4*DAY, type="REGULAR"))
    schedule.update(updateTime=FIRST-DAY, sessions=sessions)
    return fixture


def kline(t, native, forward):
    values = native_bar(t) if native else bar(389+(t-CLOSE)//STEP if forward else (t-FIRST)//STEP, t)
    return [t, *values[1:6]]


@contextmanager
def transport(at, native=False, *, forward=False, missing=(), funding_hours=8):
    from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
    from research import stock_bingx as client

    calls = []
    px = D(kline(at//STEP*STEP-STEP, native, forward)[4])
    span = funding_hours * 3_600_000

    class Synthetic(BingXNormalizedProvider):
        def _get(self, url, params):
            target = urlsplit(url)
            assert target.netloc == "open-api.bingx.com" and params["symbol"] == SYMBOL
            path = target.path.rsplit("/", 1)[1]
            calls.append(path)
            if path in ("klines", "markPriceKlines"):
                assert params["interval"] == "15m"
                rows = []
                last = params["endTime"]//STEP*STEP
                for t in range(last, last-params["limit"]*STEP, -STEP):
                    if t in missing:
                        continue
                    _, op, high, low, close, vol = kline(t, native, forward)
                    stamp = dict(time=t) if path == "klines" else dict(openTime=t, closeTime=t+STEP-1)
                    rows.append(dict(**stamp, open=op, high=high, low=low, close=close, volume=vol))
            elif path == "fundingRate":
                begin = (params["startTime"]+span-1)//span*span
                rows = [dict(symbol=SYMBOL, fundingRate="0.0001", fundingTime=t, markPrice=str(px))
                        for t in range(begin, params["endTime"]+1, span)]
            elif path == "depth":
                rows = dict(T=at, bids=[[str(px-D(".01")), "100"]], asks=[[str(px+D(".01")), "100"]])
            elif path == "premiumIndex":
                rows = dict(symbol=SYMBOL, lastFundingRate="0.0001", markPrice=str(px), updateTime=at,
                            nextFundingTime=(at//span+1)*span, fundingIntervalHours=str(funding_hours))
            else:
                raise AssertionError(path)
            return dict(code=0, data=rows)

        _historical_get = _get

    def ticker(method, host, path, headers, body):
        assert method == "GET" and host == "open-api.bingx.com" and body is None and not headers
        assert path == "/openApi/swap/v2/quote/ticker?symbol=" + SYMBOL
        calls.append("ticker")
        return dict(code=0, data=dict(symbol=SYMBOL, closeTime=at, lastPrice=str(px)))

    stock = dict(provider=Synthetic(clock=lambda: datetime.fromtimestamp(at / 1000, UTC)), clock=lambda: at)
    with (patch.object(client, "capture", partial(client.capture, **stock)),
          patch.object(client, "funding", partial(client.funding, **stock)),
          patch.object(client, "quote", partial(client.quote, transport=ticker, **stock))):
        yield calls


def factory(root, native):
    campaign = setup_factory()
    import market
    from research.stock_catalog import import_sample
    from ops.control_state import ControlGate
    from research_profile import normalize_profile
    catalogs = import_sample(root, sample())
    request(root, native or "sweep", bingx_symbol=SYMBOL)
    research = ControlGate(root).policy()["researchProfile"]
    assert research["stockUniverse"]["sourceRevision"] == catalogs["bingx"]["revision"]
    assert research["venue"] == "bingx_linear" and research["symbolUniverse"] == "stock_perpetuals"
    assert normalize_profile(research) == research
    try:
        normalize_profile(dict(research, venue="bybit_linear"))
    except ValueError:
        pass
    else:
        raise AssertionError("cross-venue profile was accepted")
    with (patch("market.page", side_effect=AssertionError("Bybit fallback")), transport(AT, native)):
        campaign.start_campaign(root, 1)
    report = market.load(root / "factory.json")
    assert report["status"] == "completed" and report["campaign_id"].startswith("bingx-"), report["recent"][0].get("reason")
    assert report["profile"]["venue"] == "BingX Linear" and "execution_policy" not in report["profile"]
    row, = report["recent"]
    assert row["status"] == "evaluated", row.get("reason")
    assert report["approved_count"] == (1 if native else 2), [s.get("reasons") for s in row["strategies"]]
    assert row["stockRoute"]["source"] == row["stockRoute"]["destination"] == "bingx"
    folder = root / "campaigns" / report["campaign_id"]
    raw = market.load(folder / "public_data" / (SYMBOL + ".json.gz"))
    assert raw["exchange"] == "bingx" and raw["symbol"] == SYMBOL
    assert len(raw["last"]) == len(raw["mark"]) == {"native":424, "occ":217, "":576}[native]
    evidence = market.load(folder / "evidence" / (SYMBOL + ".json.gz"))
    assert evidence["stockRoute"] == row["stockRoute"]
    if native == "occ":
        spec, = report["approved"]
        assert spec["strategy_parameters"] == {"ema_period": 3}
        assert spec["pulse_count"] == 36 and spec["trades"] == 35 and spec["ledger_complete"]
        assert [s["strategy_parameters"]["ema_period"] for s in row["strategies"]] == [3,5]
    elif native:
        spec, = report["approved"]
        assert spec["pulse_count"] == 14 and spec["trades"] == 7 and spec["ledger_complete"]
    else:
        decisions = [d for d in evidence["decisions"] if d["v6a"]]
        assert len(decisions) == 2 and all(d["event_id"].startswith("bingx:LAST:" + SYMBOL) for d in decisions)
        for entry in report["approved"]:
            trade = evidence["accounting"][entry["id"]]["trade_ledger"][0]
            assert trade["event_id"] == decisions[0]["event_id"] and entry["ledger_complete"]
    with (patch("market.page", side_effect=AssertionError("Bybit fallback")),
          patch("research.stock_bingx.capture", side_effect=AssertionError("resume refetched"))):
        campaign.start_campaign(root, 1)
    assert market.load(root / "factory.json")["approved"] == report["approved"]
    print("BingX Factory", report["campaign_id"], row["stockCoverage"], row["raw_sha256"])
    if not native:
        boundaries(root, research)


def boundaries(root, research):
    import campaign
    import market
    from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot
    from research import stock_replay, stock_universe
    from research.stock_catalog import import_sample

    pause = (FIRST+392*STEP, FIRST+395*STEP)
    missing = set(range(*pause, STEP))

    def replay(label, fixture, *, gap=missing):
        state = root / label
        catalog = import_sample(state, fixture)["bingx"]
        choice = dict(source="bingx", destination="bingx", symbols=[SYMBOL], filter="list")
        universe = stock_universe.resolve(state, choice, dict(venue="paper", accountId=WALLET), AT)
        plan = dict(research, stockUniverse=universe, runId=str(uuid4()))
        profile = campaign.campaign_profile(PerpetualSnapshot.from_dict(catalog), plan)
        folder = state / "campaigns" / profile["campaign_id"]
        market.save(folder / "catalog.json.gz", catalog)
        with transport(AT, missing=gap), patch("market.page", side_effect=AssertionError("Bybit fallback")):
            row = stock_replay.run(state, SYMBOL, profile, folder)
        return row, folder

    paused, folder = replay("closed", sample(pauses=[pause]))
    assert paused["status"] == "evaluated" and paused["stockCoverage"]["validBars"] == 189
    ledger = market.load(folder / "evidence" / (SYMBOL + ".json.gz"))
    for strategy in paused["strategies"]:
        trade = ledger["accounting"][strategy["id"]]["trade_ledger"][0]
        assert trade["exit_ms"]-trade["entry_ms"] == (strategy["hold_bars"]+3)*STEP
    unexpected, _ = replay("gap", sample())
    assert unexpected["reason"] == "stock_gap" and set(unexpected["stockCoverage"]["gapOpenMs"]) == missing
    unknown, _ = replay("no-calendar", SAMPLE, gap=())
    assert unknown["reason"] == "stock_unknown_session"
    from research.stock_bingx_worker import validate
    raw = market.load(folder / "public_data" / (SYMBOL + ".json.gz"))
    for altered in [dict(raw, exchange="bybit"), dict(raw, listingId="200000"),
                    dict(raw, receivedAtMs=END-1), dict(raw, last=raw["last"] + [raw["last"][0]])]:
        try:
            validate(altered, paused["stockRoute"]["instrument"], FIRST, END)
        except ValueError:
            pass
        else:
            raise AssertionError("cross-book, duplicate or future observation accepted")


def monitor(root, native):
    paper = setup_monitor(root)
    import market
    from ops.control_state import ControlGate
    from research.stock_catalog import import_sample
    from research.stock_monitor import _feed_class

    gate = ControlGate(root)
    report = json.loads((root / "factory.json").read_text())
    profile = report["profile"]["research_profile"]
    spec = report["approved"][0]
    from research.stock_worker import source_hash
    assert spec["stockWorker"] == source_hash(), "worker or catalog code changed during integration"
    assert paper.approval(spec, report["campaign_id"], profile)
    stock_feed = _feed_class(root, market.Feed)
    with closing(stock_feed(profile["stockUniverse"]["revision"])) as seed, seed.db:
        table = (seed.occ_history.table if native == "occ" else
                 seed.native_history.table if native else "observed_bars")
        times = range(END, END+48*STEP, STEP) if native else range(CLOSE-389*STEP, CLOSE-STEP, STEP)
        seed.db.executemany(f"INSERT INTO {table} VALUES(?,?,?,?)",
                            ((SYMBOL, t, json.dumps(kline(t, native, True)), t+STEP) for t in times))

    def cycle(at):
        with (patch("market.milliseconds", return_value=at), patch("paper.milliseconds", return_value=at),
              patch("market.public", side_effect=AssertionError("Bybit fallback")),
              transport(at, native, forward=True, funding_hours=1) as used):
            result = paper.cycle(db, feed, root, gate, WALLET)
            assert not result["errors"], result["errors"]
            assert result["venue"] == "BingX Linear" and result["stockUniverse"] == profile["stockUniverse"]
            calls.update(used)
            return result

    calls = set()
    path = root / "isolated.sqlite3"
    with closing(sqlite3.connect(path)) as db, closing(paper.Feed(db)) as feed:
        assert cycle(AT)["approved_count"] == report["approved_count"]
        # The minimum varies with notional. Keep the original signal book
        # while independently checking the current floor for actual orders.
        refreshed = sample(CLOSE-100)
        next(s for s in refreshed["bingx"] if s["symbol"] == SYMBOL)["tradeMinQuantity"] = "0.016"
        current = import_sample(root, refreshed)["bingx"]["listings"][SYMBOL]
        assert current["revision"] != spec["stockRoute"]["instrument"]["revision"]
        if native:
            for i in range((CLOSE-END)//STEP, 49):
                at = END+i*STEP+1000
                if i % 6 == 0:
                    import_sample(root, dict(refreshed, atMs=at-1))
                result = cycle(at)
            assert len(result["fills"]) >= 2, [r.get("reversal_reason") for r in result["observations"]]
            funding = [f for f in result["fills"] if f["action"] == "funding"]
            assert len(funding) == len({f["at_ms"] for f in funding}) > 0
            if native == "native":
                assert len(funding) == 3
            assert "fundingRate" in calls and not result["pending_funding_count"]
        else:
            at = CLOSE+100
            health = paper.health_module()
            with patch.object(health, "mark_shadow", wraps=health.mark_shadow) as shadow:
                for _ in range(40):
                    result = cycle(at)
                    if result["observations"]:
                        break
                assert shadow.call_count == 1 and shadow.call_args.args[-3:-1] == (SYMBOL, CLOSE)
            assert len(result["positions"]) == 1, [r.get("paper_entry_reason") for r in result["observations"]]
            raw, = db.execute("SELECT value FROM entry_decisions WHERE symbol=?", (SYMBOL,)).fetchall()
            signal = json.loads(raw[0])
            assert signal["side"] == "long" and signal["stockRoute"] == spec["stockRoute"]
            audit = signal["receipts"]["long"]["features"]["sweep_v6"]
            assert audit["event_id"].startswith("bingx:LAST:" + SYMBOL) and audit["v6a"]
            assert audit["event_id"].endswith(spec["stockRoute"]["instrument"]["revision"])
            assert "klines" in calls
        assert {"depth", "premiumIndex", "ticker"} <= calls, calls
        assert all(f.get("stockRoute") == spec["stockRoute"] for f in result["fills"])
        assert db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone() == (0,)
        originals = [json.loads(x) for x, in db.execute("SELECT original FROM live_signals.decisions")]
        assert originals and all(x["stockRoute"] == spec["stockRoute"] and x.get("reference_price")
                                 and "bybit_reference_price" not in x for x in originals), originals
        parity(root, profile, spec, originals, native)
    with closing(sqlite3.connect(path)) as db, closing(paper.Feed(db)) as feed:
        assert cycle(at+1)["fills"] == result["fills"]
    if not native:
        bars = result["positions"][0]["stockTimer"]["bars"]
        due = CLOSE + (bars+3)*STEP
        periods = [(CLOSE+2*STEP, CLOSE+5*STEP), (due, due+2*STEP)]
        import_sample(root, sample(due+10, pauses=periods))
        with closing(stock_feed(profile["stockUniverse"]["revision"])) as seed, seed.db:
            seed.db.executemany("INSERT INTO observed_bars VALUES(?,?,?,?)",
                                ((SYMBOL, t, json.dumps(kline(t, False, True)), t+STEP)
                                 for t in range(CLOSE, due, STEP) if not CLOSE+2*STEP <= t < CLOSE+5*STEP))
        with closing(sqlite3.connect(path)) as db, closing(paper.Feed(db)) as feed:
            waiting = cycle(due+20)
            saved, = waiting["positions"]
            assert saved.get("stockExitPending") and saved["stockTimer"]["dueMs"] == due
        with closing(sqlite3.connect(path)) as db, closing(paper.Feed(db)) as feed:
            reopened = cycle(due+2*STEP+50)
            assert not reopened["positions"]
            close, = [f for f in reopened["fills"] if f["action"] == "close"]
            assert close["at_ms"] == due+2*STEP+50 and close["stockRoute"] == spec["stockRoute"]
    print("BingX Monitor", len(originals), "signals", len(result["fills"]), "fills", sorted(calls))


def parity(root, profile, spec, originals, native):
    """Check each emitted observation against the producer on the same closed history."""
    from research import stock_bingx_worker as bx
    from research.stock_universe import source_catalog
    from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot

    listing = spec["stockRoute"]["instrument"]
    if native:
        from occ_signal import candle_frame, evaluate
        from native_signal import evaluate_signal
        start, end = CLOSE-STEP, END+48*STEP
        first = spec["history_start_ms"] if native == "occ" else start-spec["warmup_bars"]*STEP
        data = candle_frame([kline(t, native, True) for t in range(first, end, STEP)], first, end, end+1000)
        with bx.native_context():
            if native == "occ":
                model, events = evaluate(SYMBOL, spec["strategy_parameters"]["ema_period"], data, start)
            else:
                model, events = evaluate_signal(SYMBOL, spec["strategy_parameters"], data, start, profile)
        assert model.model_dump(mode="json") == spec["strategy_def"]
        for original in originals:
            assert events[original["bar_end"]-STEP][1] == original["entry_receipt_id"]
        return

    snapshot = PerpetualSnapshot.from_dict(source_catalog(root, profile["stockUniverse"]))
    raw = dict(symbol=SYMBOL, endMs=CLOSE, receivedAtMs=CLOSE+100,
               last=[kline(t, False, True) for t in range(CLOSE-384*STEP, CLOSE, STEP)])
    with snapshot.activate(CLOSE, max_age_ms=DAY), bx.sweep_context(listing):
        history = bx.signals(SYMBOL, bx.closed_rows(raw), D(listing["tickSize"]), CLOSE-STEP, CLOSE+100,
                             profile["entryWindowSeconds"])
    event, = [row for row in history["events"] if row["v6a"]]
    recorded = originals[0]["receipts"]["long"]["features"]["sweep_v6"]
    assert all(event[k] == recorded[k] for k in ("event_id", "side", "open_ms", "v6a", "classification"))


def pipeline(root, stage, native):
    (factory if stage == "factory" else monitor)(root, native)


def tradfi(root):
    """Compile all eligible symbols, then evaluate a finite public capture without padding gaps."""
    import gzip
    from pathlib import Path
    from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot
    from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
    from research import stock_bingx as client, stock_catalog
    campaign = setup_factory()
    from ops.control_state import ControlGate
    import market

    fixture = Path(__file__).parent / "fixtures" / "bingx_tradfi.json.gz"
    data = json.loads(gzip.decompress(fixture.read_bytes()))
    observed = data["observation"]
    at = observed["atMs"]
    catalog = stock_catalog.publish(root, observed, asset=stock_catalog.TRADFI)
    request(root, tradfi="Todos os perpétuos TradFi da BingX", at=at)
    research = ControlGate(root).policy()["researchProfile"]
    profile = campaign.campaign_profile(PerpetualSnapshot.from_dict(catalog), research)
    assert research["symbolUniverse"] == "tradfi_perpetuals" and research["venue"] == "bingx_linear"
    assert set(profile["symbols"]) == set(catalog["listings"])
    print("BingX TradFi", catalog["listedCount"], "listed", len(profile["symbols"]), "eligible",
          len(stock_catalog.wire(research)), "profile bytes", profile["stockWorker"])

    class Archived(BingXNormalizedProvider):
        def _get(self, url, params):
            target = urlsplit(url)
            assert target.netloc == "open-api.bingx.com"
            endpoint = target.path.rsplit("/", 1)[1]
            page = data["markets"][params["symbol"]][endpoint]["payload"]
            if endpoint in ("klines", "markPriceKlines"):
                key = "time" if endpoint == "klines" else "openTime"
                return dict(page, data=[r for r in page["data"] if r[key] <= params["endTime"]])
            return page

        _historical_get = _get

    portfolio = root / "public"
    stock_catalog.publish(portfolio, observed, asset=stock_catalog.TRADFI)
    request(portfolio, tradfi="Perpétuos TradFi da BingX. AMDUSDT, XAUUSDT e CLUSDT", at=at)
    research = ControlGate(portfolio).policy()["researchProfile"]
    aliases = research["stockUniverse"]["aliases"]
    assert set(aliases) == {"AMDUSDT", "XAUUSDT", "CLUSDT"}
    assert set(research["stockUniverse"]["symbols"]) == set(aliases.values()) == set(data["markets"])
    source = Archived(clock=lambda: datetime.fromtimestamp(at/1000, UTC))
    with (patch.object(client, "capture", partial(client.capture, provider=source, clock=lambda: at)),
          patch("market.page", side_effect=AssertionError("Bybit fallback"))):
        campaign.start_campaign(portfolio, 1)
    report = market.load(portfolio / "factory.json")
    assert report["status"] == "completed" and not report["approved"], report["status"]
    coverage = report["profile"]["stockCoverage"]
    assert set(coverage) == set(data["markets"])
    for row in report["recent"]:
        assert row["status"] == "unavailable" and row["stockRoute"]["source"] == "bingx"
        receipt = coverage[row["symbol"]]
        assert receipt["status"] in ("insufficient_sample", "gap", "unknown_session"), receipt.get("reason")
        assert receipt["validBars"] <= len(data["markets"][row["symbol"]]["klines"]["payload"]["data"])
    print("BingX public", {k:(v, coverage[v]["status"], coverage[v]["validBars"]) for k,v in aliases.items()})
