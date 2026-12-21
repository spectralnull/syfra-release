from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

import numpy as np
import pandas as pd
from quantinsight.market_data.bybit_universe import capture_bybit_universe

import campaign
import sma_crossover as sma
from market import DAY, load, save
from prepare_research import prepare
from research_profile import DEFAULT_PROFILE, SMA_DEFAULTS, SMA_PRESET
from sma_replay import simulate


SPEC = SimpleNamespace(quantity_step=D("0.00000000001"), minimum_quantity=D("0.0000001"), minimum_notional=D("1"))
PROFILE = {**DEFAULT_PROFILE, **SMA_DEFAULTS, "timeframe":"2h", "feeBps":0,"slippageBps":0}
FIRST = 1735689600000


def rows(prices, first=FIRST):
    return [[str(first+i*sma.STEP_MS), str(c), str(c+1), str(c-1), str(c), "20", str(20*c)]
            for i,c in enumerate(prices)]


def canonical():
    return np.r_[np.linspace(200,100,1150),np.linspace(100.2,200,150)]


def catalog(symbol, cut):
    instrument = dict(symbol=symbol, baseCoin="BTC", quoteCoin="USDT", settleCoin="USDT",
                      symbolType="", contractType="LinearPerpetual", status="Trading", fundingInterval=480,
                      isPreListing=False, deliveryTime="0", launchTime="1620898440000", priceFilter={"tickSize":"0.001"},
                      lotSizeFilter={"qtyStep":"0.00001","minOrderQty":"0.00001","minNotionalValue":"1"})
    provider=Mock()
    provider.instrument_pages.return_value=[("",{"time":cut,"retCode":0,"result":{
        "category":"linear","list":[instrument],"nextPageCursor":""}})]
    return capture_bybit_universe(provider,clock_ms=lambda:cut)


def mixed_fixture():
    # January 1 midnight through 140 days = 1680 candles. Pin 56 full days of OOS.
    symbol="BTCUSDT"
    prices=np.r_[canonical(),np.linspace(199.5,100,220),np.linspace(100.2,190,160)]
    cut=FIRST+len(prices)*sma.STEP_MS
    snap=catalog(symbol,cut)
    profile=campaign.campaign_profile(snap,dict(PROFILE,oosDays=56,
                      symbolUniverse="selected_crypto_usdt_perpetuals",symbols=[symbol]))
    anchor=profile["history_start_ms"]; start=cut-56*DAY
    first=(anchor-FIRST)//sma.STEP_MS
    raw=rows(prices)[first:]
    signal=sma.evaluate(symbol,sma.candle_frame(raw),start)
    events=[t for t,r in signal.items() if r["outcome"]=="PASS"]
    assert len(events) == 2, events
    # The second setup crosses just as before. A subsequent adverse close
    # produces a loss, making net PF finite under the actual approval policy.
    index=(events[-1]-anchor)//sma.STEP_MS
    close=float(raw[index][4])-4.2
    raw[index+1][1:5]=[str(close),str(close+.2),str(close-.2),str(close)]
    def endpoint(route,**params):
        if route=="funding/history":
            items=[{"symbol":symbol,"fundingRate":"0.0001","fundingRateTimestamp":str(t)}
                   for t in range(params["startTime"],params["endTime"]+1,8*3600000)]
        elif params["interval"]=="120":
            items=[r for r in raw if params["start"]<=int(r[0])<=params["end"]][::-1]
        else:
            items=[[str(t),"100","101","99","100","1","100"] for t in
                   range(params["start"],params["end"]+1,15*60000)][::-1]
        return {"kind":"recorded_bybit_rest_response","received_at_ms":cut+1000,
            "url":"https://api.bybit.com/v5/market/"+route+"?"+urlencode(dict(category="linear",**params)),
            "response":{"retCode":0,"time":cut+1000,"result":{"category":"linear","symbol":symbol,"list":items}}}
    return snap,profile,raw,endpoint


class SmaResearchTest(unittest.TestCase):
    def test_registered_backtest_sma_replay_fills_pnl_drawdown_and_open_end(self):
        frame=sma.candle_frame(rows(canonical()))
        start,end=FIRST+1000*sma.STEP_MS,FIRST+1300*sma.STEP_MS
        receipts=sma.evaluate("BTCUSDT",frame,start)
        event,=[r for r in receipts.values() if r["outcome"]=="PASS"]
        self.assertEqual(pd.to_datetime(event["confirmed_at_ms"],unit="ms",utc=True),
                         pd.Timestamp("2025-04-08T21:59:59.999Z"))
        due=range(start,end,sma.STEP_MS)
        marks={t:(D("100"),D("100")) for t in due}
        rates={t:D(0) for t in due}
        for fee,slippage in ((0,0),(4,7)):
            with self.subTest(fee=fee,slippage=slippage):
                profile=dict(PROFILE,feeBps=fee,slippageBps=slippage)
                # Equal initial quote after reserving the entry commission.
                initial=profile["initialCapitalUsdt"]
                frac=(profile["fixedQuoteUsdt"]*(1+fee/10000))/initial
                oracle=sma.backtest("BTCUSDT",frame,start,{"initial_cash":initial,"fee_rate":fee/10000,
                    "slippage_bps":slippage,"allocation_fraction":frac,"force_close_last":False})
                verdict,ledger=simulate(frame,receipts,SPEC,start,end,profile,marks,rates,sma.STEP_MS)
                trade,=ledger["trade_ledger"]
                reference,=oracle.trades
                self.assertEqual(trade["event_id"],reference.setup_event_id)
                self.assertEqual(trade["exit_reason"],reference.exit_reason)
                self.assertEqual(trade["entry_ms"],int(reference.entry_time.timestamp()*1000))
                self.assertEqual(trade["exit_ms"],int(reference.exit_time.timestamp()*1000))
                self.assertAlmostEqual(float(trade["entry"]),float(reference.entry_price),places=9)
                self.assertAlmostEqual(float(trade["exit"]),float(reference.exit_price),places=9)
                self.assertAlmostEqual(float(trade["net_usdt"]),float(reference.pnl),places=7)
                self.assertAlmostEqual(float(verdict["final_equity"]),oracle.metrics["end_equity"],places=7)
                self.assertAlmostEqual(float(verdict["max_drawdown_pct"]),oracle.metrics["max_drawdown_percent"],places=7)
        cutoff=event["bar_end"]
        verdict,ledger=simulate(frame,receipts,SPEC,start,cutoff,PROFILE,marks,rates,sma.STEP_MS)
        self.assertEqual(verdict["trades"],0)
        self.assertEqual(ledger["position_at_last_mark"]["bracket"]["event_id"],event["event_id"])

    def test_normal_factory_path_evaluates_long_only_and_approves_mixed_returns(self):
        symbol="BTCUSDT"
        snap,profile,raw,endpoint=mixed_fixture()
        with TemporaryDirectory() as folder,patch("market.page",side_effect=endpoint):
            state=Path(folder)
            archive=state/"campaigns"/profile["campaign_id"]
            save(archive/"catalog.json.gz",snap.to_dict())
            result=campaign.run_symbol(state,symbol,profile,archive)
            self.assertEqual(result["status"],"evaluated",result)
            candidate,=result["strategies"]
            self.assertEqual(candidate["outcome"],"PASS",candidate)
            self.assertEqual(candidate["rule_version"],SMA_PRESET)
            self.assertEqual(candidate["strategy_def"]["name"],sma.native_strategy(symbol,250).name)
            self.assertNotEqual(D(candidate["net_funding_usdt"]),0)
            self.assertEqual(result["history_coverage"]["evaluated_bars"],56*12)
            evidence=load(archive/"evidence"/(symbol+".json.gz"))
            self.assertEqual(len(evidence["reference"]["fills"]),4)
            self.assertTrue(all(r["short"]["outcome"]=="DISABLED" for r in evidence["decisions"]))
            self.assertEqual(prepare(PROFILE)["model"]["ruleHash"],sma.rule_hash())

    def test_compound_sma_replay_preserves_entry_selection(self):
        snap, profile, _, endpoint = mixed_fixture()
        requested = dict(profile["research_profile"], backtestSizing="available_equity")
        requested.pop("fixedQuoteUsdt")
        profile = campaign.campaign_profile(snap, requested)
        with TemporaryDirectory() as folder, patch("market.page", side_effect=endpoint):
            state = Path(folder)
            archive = state / "campaigns" / profile["campaign_id"]
            save(archive / "catalog.json.gz", snap.to_dict())
            result = campaign.run_symbol(state, "BTCUSDT", profile, archive)
            self.assertEqual(result["status"], "evaluated", result)
            candidate, = result["strategies"]
            self.assertNotIn("fixed_quote_usdt", candidate)
            self.assertEqual(candidate["backtest_sizing"], "available_equity")
            self.assertEqual(candidate["trades"], 2)

    def test_selected_unlisted_contract_and_insufficient_warmup_are_unavailable(self):
        snap,profile,raw,endpoint=mixed_fixture()
        with TemporaryDirectory() as folder,patch("market.page",side_effect=endpoint):
            state=Path(folder)
            archive=state/"campaigns"/profile["campaign_id"]
            save(archive/"catalog.json.gz",snap.to_dict())
            unlisted=campaign.run_symbol(state,"MISSINGUSDT",profile,archive)
            self.assertEqual(unlisted["reason"],"contract_missing_in_pinned_catalog")
            self.assertEqual(unlisted["strategies"],[])
            raw.pop(17)
            missing=campaign.run_symbol(state,"BTCUSDT",profile,archive)
            self.assertEqual(missing["reason"],"insufficient_sma_warmup")
            self.assertEqual(missing["history_coverage"]["warmup_bars"],999)

    def test_missing_funding_during_exposure_cannot_approve(self):
        from sma_research import contract_result
        snap,profile,raw,endpoint=mixed_fixture()
        def without_funding(route,**params):
            response=endpoint(route,**params)
            if route=="funding/history":
                response["response"]["result"]["list"]=[]
            return response
        with TemporaryDirectory() as folder,patch("market.page",side_effect=without_funding):
            state=Path(folder)
            archive=state/"campaigns"/profile["campaign_id"]
            save(archive/"catalog.json.gz",snap.to_dict())
            summary=contract_result(campaign.run_symbol(state,"BTCUSDT",profile,archive))
            self.assertEqual(summary["outcome"],"UNAVAILABLE")
            self.assertIn("missing_funding_rate_or_settlement_mark",summary["reasons"])
            self.assertGreater(summary["funding_coverage"]["missing_during_exposure"],0)
