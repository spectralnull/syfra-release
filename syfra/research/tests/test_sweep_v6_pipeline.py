"""Closed 15m Bybit fixtures via /pesquisa, both worker import paths, isolated Paper and BingX."""

import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
STEP = 900_000
FIRST = 1_795_820_832_572 // 86_400_000 * 86_400_000 - 480 * STEP
END = FIRST + 389 * STEP
CUT = FIRST + 480 * STEP + 1000
WALLET = "00-paper-wallet"
SYMBOL = "XRPUSDT"


def snapshot(now):
    from quantinsight.market_data.bybit_universe import capture_bybit_universe

    instrument = dict(
        symbol=SYMBOL,
        baseCoin="XRP",
        quoteCoin="USDT",
        settleCoin="USDT",
        symbolType="",
        contractType="LinearPerpetual",
        status="Trading",
        fundingInterval=60,
        isPreListing=False,
        deliveryTime="0",
        launchTime="1620898440000",
        priceFilter={"tickSize": "0.0001"},
        lotSizeFilter={"qtyStep": "0.1", "minOrderQty": "0.1", "minNotionalValue": "5"},
    )
    provider = Mock()
    provider.instrument_pages.return_value = [
        (
            "",
            {
                "time": now,
                "retCode": 0,
                "result": {"category": "linear", "list": [instrument], "nextPageCursor": ""},
            },
        )
    ]
    return capture_bybit_universe(provider, clock_ms=lambda: now)


def candle(i, side, veto):
    op, h, l, c = [D(n) + D(".0001") * i for n in ("14", "14.15", "13.97", "14")]
    if i == 360:
        h, l, c = map(D, ("14.10", "13.70", "13.90"))
    if i == 388:
        h, l, c = map(D, ("14.20", "13.66", "13.92" if veto else "14.03"))
    if i == 390:
        l = D("13.50")
    if side == "short":
        op, h, l, c = 30 - op, 30 - l, 30 - h, 30 - c
    return list(map(str, (FIRST + i * STEP, op, h, l, c, 20, 20 * c)))


def factory(state):
    import campaign
    from research import sweep_factory
    sweep_factory.install(campaign)
    from market import load, save
    from monitor.wallets import command
    from ops.control import dispatch
    from ops.control_state import ControlGate
    from prepare_research import prepare
    from research import journal, mcp, service
    from research_profile import V6_PRESET
    from sweep_v6 import strategy

    pinned = datetime.fromtimestamp(CUT / 1000, UTC)
    catalog = snapshot(CUT)
    save(state / "catalogs" / (pinned.date().isoformat() + ".json.gz"), catalog.to_dict())
    command(
        state / "monitor",
        dict(
            action="paper-create",
            walletId=WALLET,
            requestId=str(uuid4()),
            expectedRevision=0,
            initialCapitalUsdt="1000",
        ),
    )
    request = dict(
        requestId=str(uuid4()),
        expectedRevision=0,
        target=dict(venue="paper", accountId=WALLET),
        text="Use Sweep V6-A em 15m LAST, T8, T16 e 3R com stop no pavio e alvo de 3R. "
        "Sem piso de trades. Use a memória V6-B em observação e execute em Paper.",
    )
    with patch("research.journal.datetime", wraps=datetime) as clock:
        clock.now.return_value = pinned
        submitted = journal.submit(state, request)

    def controller(verb, args=None):
        if verb == "prepare":
            return 200, prepare(args["profile"])
        return dispatch(state, verb, args, manager=lambda: None, ensure=lambda *_: None)

    @contextmanager
    def endpoint(schema, send, explore, require_motor):
        yield lambda packet: mcp.invoke(packet, schema, send, explore), None

    def interpreter(manifest, row, transport, token):
        selection = dict(
            preset=V6_PRESET,
            oosDays=1,
            sweepExits="all",
            observeV6B=True,
            paperExecution=dict(entryMode="market", exitMode="market"),
        )
        response = transport(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": mcp.NAME,
                    "arguments": {"profile": selection, "explicitFields": list(selection)},
                },
            }
        )["result"]
        assert not response["isError"], response
        return {"outcome": "tool_called"}

    with (
        patch.object(service, "endpoint", endpoint),
        patch("ops.control_state.time.time_ns", return_value=CUT * 1_000_000),
    ):
        service.interpret(state, request["requestId"], submitted["version"], controller, interpreter)
    status = service.read_request(state, request["requestId"], controller)
    assert status["status"] == "accepted", status
    research = ControlGate(state).policy()["researchProfile"]
    assert research["observeV6B"] and research["preset"] == V6_PRESET

    # A pause/resume may mix cached rows with fresh ones. Keep the archive immutable.
    old = dict(symbol=SYMBOL, strategies=[], pairs={"old": True}, retention={})
    from factory import v6_report
    report = state / "published" / "factory.json"
    campaign.save(report, dict(sweep_comparison=v6_report.report([old], research), recent=[old]))
    published = load(report)
    assert "sweep_comparison" not in published
    assert published["recent"] == [dict(symbol=SYMBOL, strategies=[])]
    assert "pairs" in old

    assert "bingx" in __import__("research_profile").capabilities()["registeredStrategies"][V6_PRESET]["destinations"]
    paper_profile = campaign.campaign_profile(catalog, research)
    assert "execution_policy" not in paper_profile
    from factory.prepare_research import prepare
    from research_profile import PRESET, normalize_profile
    from execution.campaign_policy import with_execution_terms, read_proposal
    from execution.store import ExecutionError
    for preset in (PRESET, V6_PRESET):
        for timed in (True, False):
            for compound in (False, True):
                test = dict(research, preset=preset, maxPositions=5, runId=str(uuid4()),
                            initialCapitalUsdt=100, entryWindowSeconds=45)
                test.pop("paperExecution")
                if preset == V6_PRESET:
                    test["sweepExits"] = "timed" if timed else "3R"
                else:
                    for key in ("observeV6B", "sweepExits", "minClosedTrades"):
                        test.pop(key, None)
                if not timed:
                    test["exitMode"] = "sweep_wick_3r"
                if compound:
                    test.pop("fixedQuoteUsdt")
                    test["backtestSizing"] = "available_equity"
                compiled = prepare(test)
                effective = compiled["profile"]
                assert effective == normalize_profile(test)
                if compound:
                    assert "fixedQuoteUsdt" not in effective and "compatibleModels" not in compiled
                    assert compiled["model"] != fixed_model
                else:
                    fixed_model = compiled["model"]
                published = campaign.campaign_profile(catalog, effective)
                assert ("fixed_quote_usdt" in published) != compound
                assert ("budgetUsdt" in published["execution_policy"]["limits"]) != compound
                account = dict(id="test", uid="isolated", env="vst", venue="bingx")
                with patch("execution.campaign_policy.factory_header", return_value=(published["campaign_id"], published)), \
                        patch("execution.campaign_policy.selected_request", return_value=(test["runId"], True)):
                    proposal, _ = read_proposal(state, account)
                    if compound:
                        try:
                            with_execution_terms(proposal, {}, environment="vst")
                        except ExecutionError:
                            pass
                        else:
                            raise AssertionError("Missing allocation accepted")
                    for venue_leverage in (False, True):
                        terms = {"positionSizing": "margin_per_slot"}
                        if venue_leverage:
                            terms["useVenueLeverage"] = True
                        reviewed = with_execution_terms(proposal, terms, environment="vst", reviewed_margin=D(150))
                        bound = reviewed["policy"]
                        assert (bound["budgetUsdt"], bound["orderCapUsdt"], bound["maxPositions"]) == ("150", "30", 5)
                        assert bool(bound.get("useVenueLeverage")) == venue_leverage
                        assert bound["maxLeverage"] == "10"
                        if venue_leverage:
                            assert bound["authorizedEntryWindowSeconds"] == 45 and reviewed["policyRef"] != capped_reference
                        else:
                            capped_reference = reviewed["policyRef"]
                if compound and preset == V6_PRESET:
                    save(state / ("equity-" + test["sweepExits"] + ".json"), published)

    for exits in ("timed", "3R"):
        live = dict(research, sweepExits=exits, maxPositions=5, runId=str(uuid4()))
        live.pop("paperExecution")
        if exits == "3R":
            live["exitMode"] = "sweep_wick_3r"
        profile = campaign.campaign_profile(catalog, live)
        policy = profile["execution_policy"]
        assert policy["campaignId"] == profile["campaign_id"] != paper_profile["campaign_id"]
        assert policy["preset"] == V6_PRESET and policy["limits"]["maxPositions"] == 5
        assert policy["limits"].get("exitMode") == live.get("exitMode")
        from execution.campaign_policy import read_proposal
        from execution.store import ExecutionError
        account = dict(id="test", uid="isolated", env="vst", venue="bingx")
        with patch("execution.campaign_policy.factory_header", return_value=(policy["campaignId"], profile)), \
                patch("execution.campaign_policy.selected_request", return_value=(live["runId"], True)):
            proposal, request_id = read_proposal(state, account)
            assert request_id == live["runId"]
            assert proposal["campaignId"] == profile["campaign_id"]
            assert proposal["policy"]["universe"] == "intersection"
            try:
                read_proposal(state, dict(account, venue="bybit"))
            except ExecutionError:
                pass
            else:
                raise AssertionError("Unexpected Bybit V6-A policy")
        isolated = state / ("live-" + exits)
        save(isolated / "catalogs" / (pinned.date().isoformat() + ".json.gz"), catalog.to_dict())
        command_live = dict(requestId=live["runId"], expectedRevision=0, periodEnd=pinned.date().isoformat(),
                            profile=live, paperEntries=False)
        with patch("ops.control_state.time.time_ns", return_value=CUT * 1_000_000):
            code, body = dispatch(isolated, "research", command_live, manager=lambda: None, ensure=lambda *_: None)
        assert code == 202 and not body["paperEntries"], (code, body)
        save(state / ("profile-" + exits + ".json"), profile)

    def capture(route, **q):
        if route == "funding/history":
            data = [
                dict(fundingRate="0.0001", fundingRateTimestamp=str(t), symbol=SYMBOL)
                for t in range(q["startTime"], q["endTime"] + 1, 4 * STEP)
            ]
        else:
            data = [
                candle((t - FIRST) // STEP, side, veto) for t in reversed(range(q["start"], q["end"] + 1, STEP))
            ]
        return dict(
            kind="recorded_bybit_rest_response",
            received_at_ms=CUT,
            url="https://api.bybit.com/v5/market/" + route + "?" + urlencode(dict(category="linear", **q)),
            response=dict(retCode=0, time=CUT, result=dict(symbol=SYMBOL, category="linear", list=data)),
        )

    # Identical candles and exits, only sizing changes. The native strategy
    # and admission metadata must travel from the Factory to the Monitor.
    side, veto = "long", False
    for mode in ("timed", "3R"):
        profile = load(state / ("equity-" + mode + ".json"))
        root = state / ("compound-" + mode)
        folder = root / "campaigns" / profile["campaign_id"]
        save(folder / "catalog.json.gz", catalog.to_dict())
        with patch("market.page", side_effect=capture), patch("factory.candidates.sweep_strategy") as other:
            row = campaign.run_symbol(root, SYMBOL, profile, root)
            other.assert_not_called()
        evidence = load(folder / "evidence" / (SYMBOL + ".json.gz"))
        for spec in row["strategies"]:
            assert spec["backtest_sizing"] == "available_equity" and "fixed_quote_usdt" not in spec
        assert evidence["accounting"].keys() == {s["id"] for s in row["strategies"]}
        assert row["strategies"] and "pairs" not in evidence and "retention" not in row
        assert all(s["rule_version"] == V6_PRESET for s in row["strategies"])
        for ledger in evidence["accounting"].values():
            assert D(ledger["equity"][0]) == 100
            first = ledger["trade_ledger"][0]
            assert 98 < abs(D(first["signed_quantity"])) * D(first["entry"]) < 100

    fixtures = []
    for side, veto in (("long", False), ("short", False), ("long", True), ("short", True)):
        root = state / (side + str(veto))
        previous = None
        for observe in (False, True):
            profile = campaign.campaign_profile(catalog, dict(research, observeV6B=observe))
            folder = root / "campaigns" / profile["campaign_id"]
            save(folder / "catalog.json.gz", catalog.to_dict())
            with patch("market.page", side_effect=capture):
                row = campaign.run_symbol(root, SYMBOL, profile, root)
            audit = load(folder / "evidence" / (SYMBOL + ".json.gz"))
            (event,) = [e for e in audit["decisions"] if e["side"] == side and e["open_ms"] == END - STEP]
            assert event["side"] == side and event["veto"] == veto and ("memory" in event) == observe, event
            assert len(audit["accounting"]) == len(row["strategies"]) == 3
            assert "pairs" not in audit and "pairs" not in row and "retention" not in row
            assert audit["sweep_factory_source"] == sweep_factory.SOURCE
            for spec in row["strategies"]:
                trades = audit["accounting"][spec["id"]]["trade_ledger"]
                assert len(trades) == int(not veto), trades
                if trades:
                    assert trades[0]["entry_ms"] == END and trades[0]["event_id"] == event["event_id"]
                    if spec["hold_bars"]:
                        assert trades[0]["exit_ms"] == END + spec["hold_bars"] * STEP
            current = audit["accounting"], row["coverage"]
            if previous is not None:
                assert previous == current
            previous = current
        if not veto:
            sample = campaign.campaign_profile(catalog, dict(research, minClosedTrades=2))
            save(root / "campaigns" / sample["campaign_id"] / "catalog.json.gz", catalog.to_dict())
            with patch("market.page", side_effect=capture):
                rejected = campaign.run_symbol(root, SYMBOL, sample, root)
            assert len(rejected["strategies"]) == 3
            assert all(s["outcome"] == "INSUFFICIENT_SAMPLE" for s in rejected["strategies"])
        spec = row["strategies"][-1]
        spec.update(
            strategy_def=strategy(SYMBOL, None, spec["fixed_quote_usdt"]).model_dump(mode="json"),
            entry_window_seconds=research["entryWindowSeconds"],
        )
        fixtures.append([event, spec])
    save(state / "fixtures.json", fixtures)


def monitor(state):
    import market
    import paper
    import signal_outbox
    import sweep_v6
    from execution.engine import eligible, ExecutionError

    from research_profile import DEFAULT_PROFILE
    from factory.candidates import sweep_strategy
    v5 = dict(DEFAULT_PROFILE, backtestSizing="available_equity")
    v5.pop("fixedQuoteUsdt")
    timed = sweep_strategy(SYMBOL, 8, None)
    assert paper.strategy_approval(dict(symbol=SYMBOL, hold_bars=8, strategy_id=timed.name,
                                        strategy_def=timed.model_dump(mode="json")), v5)
    for event, spec in json.loads((state / "fixtures.json").read_text()):
        side, veto = event["side"], event["veto"]
        with closing(sqlite3.connect(":memory:")) as db, patch("market.milliseconds", return_value=END):
            st = paper.ledger(db)
            signal_outbox.attach(db, state / (side + str(veto)))
            feed = market.Feed(db)
            feed.catalog = snapshot(END)
            for i in range(389):
                row = candle(i, side, veto)
                received = FIRST + (i + 1) * STEP
                feed.store_capture(
                    SYMBOL, ({"list": [row], "symbol": SYMBOL}, received, received, received), received
                )
                if i == 387:
                    feed.advance_model(spec, received - STEP)
            signal = feed.signals(spec)
            receipt = signal["receipts"][side]
            audit = receipt["features"]["sweep_v6"]
            assert receipt["available_at"] == event["available_at_ms"] == END
            assert receipt["reasons"] == event["reasons"]
            assert signal["side"] == (None if veto else side)
            for key in ("v5", "v6a", "classification", "event_id", "memory", "zone_ids"):
                assert audit[key] == event[key], (audit, event)
            for exits, holds in (("timed", [8, 16]), ("3R", [None])):
                profile = json.loads((state / ("profile-" + exits + ".json")).read_text())
                research = profile["research_profile"]
                campaign = profile["campaign_id"]
                candidates = []
                for hold in holds:
                    native = sweep_v6.strategy(SYMBOL, hold, spec["fixed_quote_usdt"])
                    candidate = dict(spec, campaign_id=campaign, strategy_id=native.name, hold_bars=hold,
                                     strategy_def=native.model_dump(mode="json"), trades=10, ledger_complete=True,
                                     net_gains_usdt="50", net_losses_usdt="10", max_drawdown_fraction=[1,100], outcome="PASS")
                    candidate.pop("paper_execution")
                    if hold:
                        candidate.pop("exit_mode")
                        candidate.pop("risk_multiple")
                    else:
                        candidate["exit_mode"] = "sweep_wick_3r"
                    assert paper.approval(candidate, campaign, research), candidate
                    assert not paper.approval(dict(candidate, rule_hash="v5"), campaign, research)
                    other = json.loads((state / ("equity-" + exits + ".json")).read_text())
                    dynamic = dict(candidate, campaign_id=other["campaign_id"], backtest_sizing="available_equity",
                                   strategy_def=sweep_v6.strategy(SYMBOL, hold, None).model_dump(mode="json"))
                    check = lambda row: paper.approval(row, other["campaign_id"], other["research_profile"])
                    assert not check(dynamic)
                    dynamic.pop("fixed_quote_usdt")
                    assert check(dynamic), dynamic
                    assert not check(dict(dynamic, strategy_def=candidate["strategy_def"]))
                    candidates.append(candidate)
                key, definition = paper.entry_definition(candidates[0])
                variants = [signal_outbox.variant(c, END - 1) for c in candidates]
                for _ in range(2):
                    paper.shared_signal(db, feed, dict(candidates[0], strategy_def=definition),
                                        END, key, variants, paper_entries=False)
                events = [json.loads(r[0]) for r in db.execute(
                    "SELECT payload FROM live_signals.live_signal_events WHERE json_extract(payload,'$.campaign_id')=?",
                    (campaign,))]
                assert len(events) == int(not veto), events
                if events:
                    published, = events
                    assert published["side"] == side and len(published["eligible_strategies"]) == len(holds)
                    assert published.get("exit_mode") == research.get("exitMode")
                    if exits == "3R":
                        assert D(published["sweep_stop_price"]) == D(row[3 if side == "long" else 2])
                    account = dict(venue="bingx", campaign=campaign, boundary=END - STEP)
                    assert eligible(published, account, END)["hold_bars"] in holds
                    for wrong, when in ((dict(account, venue="bybit"), END),
                                        (account, END + research["entryWindowSeconds"] * 1000 + 1)):
                        try:
                            eligible(published, wrong, when)
                            raise AssertionError("Invalid venue or expired receipt accepted")
                        except ExecutionError:
                            pass
            feed.close()
            feed = market.Feed(db)
            feed.catalog = snapshot(END)
            feed.store_capture(SYMBOL, ({"list": [row], "symbol": SYMBOL}, END, END + 1, END), END)
            again = feed.signals(spec)["receipts"][side]
            assert again["features"]["sweep_v6"]["event_id"] == event["event_id"]
            assert again["reasons"] == receipt["reasons"] and again["outcome"] == receipt["outcome"]
            feed.close()
            if not veto:
                q = dict(
                    at=END + 10,
                    event=END + 10,
                    last=row[4],
                    mark=row[4],
                    bid=row[4],
                    ask=row[4],
                    next_funding=END + STEP,
                )
                assert paper.enter(db, st, spec, signal, q), signal
                position = st["positions"][SYMBOL]
                assert D(position["stop_price"]) == D(row[3 if side == "long" else 2])
                assert position["receipt_id"] == receipt["id"]
            assert db.execute("SELECT count(*) FROM live_signals.live_signal_events WHERE json_extract(payload,'$.campaign_id')=?",
                              (spec["campaign_id"],)).fetchone()[0] == 0


class SweepPipeline(unittest.TestCase):
    def test_single_sweep_monitor_and_paper(self):
        from research.databank import motor_python

        worker = Path(os.getenv("SYFRA_STRATEGY_RUNTIME_DIR", ROOT.parent / "zustmme")).resolve()
        engine = motor_python()
        if not (worker / "sweep_v6.py").is_file() or not Path(engine).is_file():
            self.skipTest("Requires Sweep V6 and the installed AlgoMaker interpreter")
        from research.alg_runtime import quantinsight_root
        qi = quantinsight_root()
        deps = os.getenv(
            "QI_EXTRA_PACKAGES",
            str(Path.home() / "Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"),
        )
        with TemporaryDirectory() as folder:
            for stage in ("factory", "monitor"):
                paths = [str(qi / "src"), str(worker / stage), str(ROOT), str(worker), deps]
                env = dict(
                    os.environ,
                    PYTHONPATH=os.pathsep.join(paths),
                    OPENBLAS_NUM_THREADS="1",
                    OMP_NUM_THREADS="1",
                    SYFRA_CAMPAIGN_SCOPE="paper",
                    SYFRA_EXECUTION_DIR=str(Path(folder) / "unused"),
                )
                proc = subprocess.run(
                    [engine, "-B", __file__, stage, folder],
                    env=env,
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("factory", "monitor"):
        (factory if sys.argv[1] == "factory" else monitor)(Path(sys.argv[2]))
    else:
        unittest.main()
