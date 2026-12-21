"""Offline native strategy contracts, with a simulated interpreter and installed AlgoMaker."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import patch
from importlib.util import find_spec
from research.tests.test_mining import CUT,STEP,SYMBOL,WALLET,candle,page,pipeline

TEXT = ("Full Mining independente com Supertrend do AlgoMaker em LAST 15m. Teste BTCUSDT. "
        "Períodos 3 e 5, multiplicadores de 1 a 1,5 com passo 0,5. LONG quando dir cruza acima de zero, "
        "SHORT quando cruza abaixo de zero, Stop and Reverse. Aquecimento de 35 barras. "
        "Treino de 1 dias e duas validações cronológicas de 1 dias. OOS de 1 dia. "
        "10 simulações em blocos de 1 dias. DD máximo de 35%. Apenas Paper.")


def cross(kind,key="st",output="dir",value=0):
    return dict(kind=kind,left=dict(kind="ref",id=key,output=output),right=dict(kind="const",value=value))


def proposal():
    from native_contract import PRESET
    from research_profile import SELECTED_UNIVERSE
    spec = dict(indicators=[dict(id="st",code="SUPERTREND")],warmupBars=35,
                entry_long=cross("crossover"),entry_short=cross("crossunder"))
    return dict(preset=PRESET,nativeStrategy=spec,exitMode="stop_and_reverse",
                symbolUniverse=SELECTED_UNIVERSE,symbols=[SYMBOL],oosDays=1,maxDrawdownPctInclusive=35,
                strategyParameters={"st.period":[5,3],"st.mult":dict(min=1,max=1.5,step=.5)},
                mining=dict(mode="full_mining",trainDays=1,validationDays=1,folds=2,blockDays=1,simulations=10))


def price(i):
    k = i%24
    return 100+(min(k,24-k) if i%96<72 else (i%4<2)*3)


def bars(route,**params):
    data = page(route,**params)
    if route!="funding/history":
        for row in data["response"]["result"]["list"]:
            t = int(row[0])
            i = (t-CUT)//STEP
            row[:] = candle(t,price(i),price(i+1))
    return data


def combined():
    p = proposal()
    rule = dict(indicators=[dict(id="avg",code="EMA",params={"source":"close","period":5}),
                            dict(id="momentum",code="RSI",params={"period":7})],
                entry_long=dict(kind="and",children=[
                    dict(kind="cmp",op=">",left=dict(kind="series",field="close"),
                         right=dict(kind="ref",id="avg",output="value")),
                    cross("crossover","momentum","value",50)]),
                exit_long=cross("crossunder","momentum","value",50),warmupBars=40)
    return dict(p,exitMode="signal_exit",nativeStrategy=rule,strategyParameters={})


def prepare(profile):
    from prepare_research import prepare
    from research_profile import DEFAULT_PROFILE
    values = dict(DEFAULT_PROFILE,**profile)
    values.pop("fixedQuoteUsdt")
    return prepare(values)


def factory(state):
    report = pipeline(state,composition=(TEXT,proposal()),pages=bars)
    assert report["approved_count"]==1,report["mining"]
    row = report["approved"][0]
    assert row["zone_source"] is None and row["source"]=="AlgoMaker.native@1"
    assert row["strategy_parameters"]=={"st.mult":1.5,"st.period":3}
    assert row["strategy_def"]["indicators"]==[dict(code="SUPERTREND",id="st",params={"period":3,"mult":1.5})]
    assert report["mining"]["totals"]["executed"]==4
    return report


def single_side_factory(state):
    p = dict(combined(),minProfitFactorExclusive=1)
    text = ("Full Mining. Teste BTCUSDT. Apenas LONG por EMA e RSI com saída por sinal sem reentrada. "
            "PF > 1. Paper.")
    report = pipeline(state,composition=(text,p),pages=bars)
    assert report["approved_count"]==1 and report["mining"]["totals"]["selected"]==1
    return report


def monitor(state):
    import gzip
    import sqlite3
    from contextlib import closing
    import market, paper, wallets
    from ops.control_state import ControlGate
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot

    gate = ControlGate(state)
    report = json.loads((state/"factory.json").read_text())
    selected = report["approved"][0]
    profile = report["profile"]["research_profile"]
    assert paper.approval(selected,report["campaign_id"],profile)
    assert not paper.approval(dict(selected,native_strategy={}),report["campaign_id"],profile)
    with gzip.open(state/"catalogs/2026-01-01.json.gz","rt") as stream:
        snapshot = BybitUniverseSnapshot.from_dict(json.load(stream))
    ledger = wallets.db_path(state/"monitor",WALLET)
    def cycle(i):
        now = CUT+i*STEP+1000
        tick = dict(at=now,event=now,last="101",mark="101",bid="101",ask="101",next_funding=CUT+86400000)
        with closing(sqlite3.connect(ledger)) as db, closing(market.Feed(db)) as feed:
            feed.catalog = snapshot
            history = feed.native_history
            with db:
                db.executemany(f"INSERT OR IGNORE INTO {history.table} VALUES(?,?,?,?)",
                    ((SYMBOL,CUT+j*STEP,json.dumps(candle(CUT+j*STEP,price(j),price(j+1))),CUT+(j+1)*STEP+250)
                     for j in range(i)))
            with patch("paper.quote",return_value=tick),patch("market.milliseconds",return_value=now), \
                    patch("paper.milliseconds",return_value=now),patch("market.public",side_effect=AssertionError):
                result = paper.cycle(db,feed,state,gate,wallet_id=WALLET)
                assert not result["errors"],result["errors"]
                assert db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone()[0]==0
                return result
    assert not cycle(0)["positions"]
    for i in range(1,33):
        result = cycle(i)
    count = len(result["fills"])
    assert count>=2 and len(cycle(i)["fills"])==count, count
    if profile["exitMode"]=="signal_exit":
        with closing(sqlite3.connect(ledger)) as db:
            traces = [json.loads(v) for v, in db.execute("SELECT value FROM reversal_events")]
        assert any(r["reversal_reason"]=="signal_exit" and list(r["legs"])==["close"] for r in traces)
        assert not any(r["actual_side"]=="short" for r in traces)
    return count


@skipUnless(find_spec("mm_engine") and find_spec("native_contract"),"Use the installed worker interpreter")
class Composition(TestCase):
    def test_retry_paper_only_grid_reaches_confirmation_without_dispatch(self):
        text = (
            "Execute Full Mining com Supertrend em candles LAST fechados de 15 minutos de todos os "
            "perpétuos cripto USDT da Bybit Linear. Janela móvel com 384 candles anteriores. "
            "Pesquise st.period de 5 a 30 com passo 1 e st.mult de 1,50 a 3,00 com passo 0,25. "
            "LONG quando dir cruza acima de zero e SHORT quando cruza abaixo. Stop and Reverse. "
            "Encerre a posição existente e abra uma posição na direção oposta. "
            "Não utilize piramidagem, stop loss adicional, take profit,\ntrailing stop ou saída temporal. "
            "Use 100 USDT por backtest e patrimônio disponível. Não utilize nominal fixo por entrada. "
            "Treino de 90 dias e três validações de 30 dias. Monte Carlo com 1.000 simulações. "
            "Reserve os últimos 90 dias UTC completos. PF líquido > 1,20 e drawdown máximo < 10%. "
            "Use quatro workers.\n"
            f"Utilize exclusivamente a carteira Paper {WALLET}.\n"
            "Divida a margem dedicada ao Monitor em 27 parcelas iguais\n(maxPositions=27).\n"
            "Utilize no máximo uma parcela de margem por posição,\n"
            "permitindo até 27 posições simultâneas e somente uma\nposição por contrato.\n"
            "Use alavancagem simulada de 1x. Spread máximo de 15 bps no livro da Bybit. "
            "Admita as entradas em até 120 segundos após o fechamento.\n"
            "Não utilize contas Live e não envie ordens reais."
        )
        spec = proposal()["nativeStrategy"]
        spec["warmupBars"] = 384
        profile = dict(preset=proposal()["preset"], nativeStrategy=spec, exitMode="stop_and_reverse",
                       strategyParameters={"st.period": dict(min=5,max=30,step=1),
                                           "st.mult": dict(min=1.5,max=3,step=.25)},
                       mining=dict(mode="full_mining", simulations=1000), factoryCpuCores=4,
                       initialCapitalUsdt=100, maxPositions=27, entryWindowSeconds=120, oosDays=90,
                       minProfitFactorExclusive=1.2, drawdownComparison="lt", maxDrawdownPctInclusive=10)
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            message = pipeline(state, preview_only=True, composition=(text,profile), retry_unsupported=True)
            self.assertFalse((state / "control.sqlite3").exists())
            self.assertFalse((state / "factory.json").exists())
        for term in ("configurações (182)", "1000 simulações por configuração", "4 workers",
                     f"Carteira Paper {WALLET}", "margem por vaga", "limite de posições (27)",
                     "entrada em 120 s", "Responda confirmo"):
            self.assertIn(term, message)

    def test_complete_installed_catalog(self):
        from native_signal import catalog,probe,strategy
        self.assertIn("SUPERTREND",catalog())
        for code,meta in catalog().items():
            for output in meta["outputs"]:
                with self.subTest(code=code,output=output):
                    def predicate(op):
                        return dict(kind="cmp",left=dict(kind="ref",id="ind",output=output),
                                    right=dict(kind="const",value=0),op=op)
                    spec = dict(indicators=[dict(id="ind",code=code)],
                                entry_long=predicate(">"),entry_short=predicate("<"))
                    model = strategy(SYMBOL,spec,"stop_and_reverse",{})
                    probe(model,spec,"stop_and_reverse")

    def test_reject_unknown_fields_future_and_implicit_filters(self):
        from research import composition
        from research.journal import ResearchError
        from research_profile import capabilities
        from native_contract import PRESET
        from research.position_policy import preflight
        manifest = capabilities()
        self.assertIn("signal_exit",manifest["registeredStrategies"][PRESET]["exitModes"])
        with self.assertRaises(ResearchError):
            composition.guard(["estrategia independente sem sweep"],manifest["defaults"])
        self.assertEqual(preflight(proposal(),dict(manifest,compositionIssues=["stale"])),("blocked","stale"))
        bad = proposal()
        del bad["mining"]
        with self.assertRaises(ResearchError):
            composition.validate(bad,manifest)
        for change in (dict(shift=-1),dict(output="absent"),dict(id="unknown"),dict(code="exec"),dict(shift=1000)):
            p = proposal()
            p["nativeStrategy"]["entry_long"]["left"].update(change)
            with self.assertRaises(ValueError):
                prepare(p)
        for axis in ({"st.period":3.5},{"st.mult":7},{"st.period":True},{"other.period":4},{"st.missing":1}):
            with self.assertRaises(ValueError):
                prepare(dict(proposal(),strategyParameters=axis))
        for change in (dict(technicalSearch={}),dict(exitMode="signal_exit"),dict(timeframe="2h")):
            with self.assertRaises(ValueError):
                prepare(dict(proposal(),**change))
        for code in ("unknown","os.system"):
            p=proposal()
            p["nativeStrategy"]["indicators"][0]["code"]=code
            with self.assertRaises(ValueError):
                prepare(p)

    def test_combination_without_new_preset_or_forced_reentry(self):
        from native_signal import evaluate_signal
        from occ_signal import candle_frame
        from factory.stop_and_reverse import simulate
        from test_sma_research import catalog
        p = prepare(combined())["profile"]
        start = CUT-96*STEP
        rows = [candle(CUT+i*STEP,price(i),price(i+1)) for i in range(-136,0)]
        frame = candle_frame(rows,start-40*STEP,CUT,CUT)
        _,events = evaluate_signal(SYMBOL,{},frame,start,p)
        _,earlier = evaluate_signal(SYMBOL,{},frame.iloc[:-24],start,p)
        self.assertTrue(earlier)
        self.assertEqual(earlier,{k:v for k,v in events.items() if k<CUT-24*STEP})
        snap = catalog(SYMBOL,CUT)
        spec = snap.contract_at(SYMBOL,decision_at_ms=CUT,max_age_ms=86400000)
        from decimal import Decimal as D
        prices = {int(r[0]):(D(r[1]),D(r[4])) for r in rows}
        book = simulate((prices,prices,{},None),events,spec,start,CUT,STEP,p)
        self.assertGreater(book["trades"],0)
        self.assertTrue(all(D(x["signed_quantity"])>0 for x in book["trade_ledger"]))
        self.assertEqual(len(book["fills"]),len({r["at_ms"] for r in book["fills"]}))

    def test_decimal_grid_and_identity(self):
        from native_entries import catalog
        from research import mining
        from research_profile import capabilities
        a = proposal()
        mining.configure(a,capabilities())
        self.assertEqual(a["strategyParameters"]["st.mult"],[1,1.5])
        model = prepare(a)["model"]
        self.assertEqual(model["provenance"]["catalog"]["SUPERTREND"],catalog()["SUPERTREND"])
        self.assertEqual(prepare(proposal())["model"],model)
        a["nativeStrategy"]["entry_long"]["right"]["value"]=0.1
        self.assertNotEqual(prepare(a)["model"]["modelsHash"],model["modelsHash"])
        self.assertEqual(mining.expand(dict(min=.1,max=.3,step=.1),dict(type="number")),[.1,.2,.3])


if __name__=="__main__":
    import sys
    if sys.argv[1]=="factory":
        print(factory(Path(sys.argv[2]))["mining"]["totals"])
    elif sys.argv[1]=="monitor":
        print("Paper fills",monitor(Path(sys.argv[2])))
