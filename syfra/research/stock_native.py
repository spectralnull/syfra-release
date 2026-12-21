"""Independent offline LAST studies. No worker launch, wallet access or order transport."""
import argparse
from datetime import UTC, datetime
from decimal import Decimal as D
import gzip
from importlib.metadata import version
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from . import stock_catalog as catalogs, stock_universe as stocks
from .alg_runtime import WORKER, link, quantinsight_root

STEP = 900_000


def _instant(ms):
    return datetime.fromtimestamp(ms / 1000, UTC)


def _bingx(raw, item, start, end, at):
    from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
    from quantinsight.market_data.models import Exchange, ExchangeProduct

    if raw["listingId"] != item["listingId"]:
        raise ValueError("stock_listing_mismatch")
    symbol = item["symbol"]
    pages = {}
    for key in ("last", "mark", "funding", "quote"):
        page = raw[key]
        url = urlsplit(page["url"])
        query = parse_qs(url.query)
        if (url.scheme != "https" or url.netloc != "open-api.bingx.com" or query["symbol"] != [symbol]
                or not raw["to_ms"] <= page["received_at_ms"] <= at
                or (key in ("last","mark") and query.get("interval") != ["15m"])):
            raise ValueError("stock_wrong_book_or_clock")
        field = {"last": "time", "mark": "openTime", "funding": "fundingTime"}.get(key)
        records = [r for r in page["data"] if start <= r[field] < end] if field else page["data"]
        if field and len({r[field] for r in records}) != len(records):
            raise ValueError("stock_duplicate_observation")
        pages[url.path] = records

    class Archived(BingXNormalizedProvider):
        def _get(self, url, params):
            if params["symbol"] != symbol:
                raise ValueError("stock_wrong_api_symbol")
            return {"code": 0, "data": pages[urlsplit(url).path]}

    provider = Archived(clock=lambda: _instant(at))
    market = dict(exchange=Exchange.BINGX, product=ExchangeProduct.PERPETUALS, symbol=symbol)
    last = provider.get_ohlcv(**market, interval="15m")
    mark = provider.get_mark_ohlcv(**market, interval="15m")
    funding = provider.get_funding_rate(**market, start_time=_instant(start), end_time=_instant(end - 1))
    quote = provider.get_funding_rate(**market)[0]
    interval = int(quote.funding_interval_hours * 3_600_000)

    def candles(series):
        return {int(r.open_time.timestamp()*1000): (r.open, r.high, r.low, r.close, r.volume)
                for r in series if r.closed}

    return (candles(last), candles(mark),
            {int(r.settlement_time.timestamp()*1000): r.funding_rate for r in funding if r.settled}, interval)


def _bybit(raw, item, start, end, at):
    from .stock_replay import _validate_pages
    _validate_pages(raw, item["symbol"], raw["to_ms"])
    tapes = []
    for name in ("last","mark","funding"):
        tape = {}
        for page in raw[name]:
            if page["received_at_ms"] > at:
                raise ValueError("stock_data_unavailable_at_cut")
            for row in page["response"]["result"]["list"]:
                stamp = int(row["fundingRateTimestamp"] if name == "funding" else row[0])
                if not start <= stamp < end:
                    continue
                if name == "funding":
                    value = D(row["fundingRate"])
                else:
                    value = tuple(map(D,row[1:6]))
                if stamp in tape:
                    raise ValueError("stock_duplicate_observation")
                tape[stamp] = value
        tapes.append(tape)
    return (*tapes, item["fundingIntervalMs"])


def _study(route, raw, plan, at):
    import pandas as pd
    from native_signal import evaluate_signal
    from native_contract import PRESET
    from stop_and_reverse import simulate
    from roi_replay import valid

    item = route["instrument"]
    symbol, venue = item["symbol"], item["exchange"]
    start, end = plan["startMs"], plan["endMs"]
    if (raw["symbol"] != symbol or not raw["from_ms"] <= start < end <= raw["to_ms"] <= at
            or start % STEP or end % STEP or start < item["regularFromMs"]):
        raise ValueError("stock_history_identity_or_range")
    if any(D(item[k]) != 1 for k in ("unitsPerContract", "priceFactor")):
        raise ValueError("stock_ledger_requires_unit_contract")
    last, mark, funding, interval = {"bybit": _bybit, "bingx": _bingx}[venue](raw, item, start, end, at)
    warm = plan["nativeStrategy"].get("warmupBars",384)
    grid = catalogs.engine().coverage(item, sorted(last), start, end, STEP, warmup=warm, as_of_ms=at)
    summary = {k:v for k,v in grid.items() if k not in ("segments","validOpenMs")}
    if grid["status"] != "ok":
        return dict(status=grid["status"], coverage=summary)
    times = grid["validOpenMs"]
    if len(grid["segments"]) != 1 or times != list(range(start,end,STEP)):
        return dict(status="stock_native_requires_contiguous_segment", coverage=summary)
    if not interval or interval <= 0 or interval % STEP:
        raise ValueError("stock_funding_clock_unavailable")
    for t in times:
        if not valid(last[t][:4]) or not last[t][4].is_finite() or last[t][4] < 0:
            raise ValueError("stock_invalid_last")
        if t not in mark or not valid(mark[t][:4]):
            raise ValueError("stock_missing_or_invalid_mark")
        if t % interval == 0 and (t not in funding or not funding[t].is_finite()):
            raise ValueError("stock_missing_funding")
    fees = plan["costs"][venue]
    if (set(fees) != {"feeBps","slippageBps"} or
            any(not 0 <= D(str(v)) < 10000 for v in fees.values())):
        raise ValueError("stock_missing_source_costs")
    profile = {k:plan[k] for k in ("nativeStrategy","exitMode","initialCapitalUsdt",
                                  "minProfitFactorExclusive","maxDrawdownPctInclusive")}
    profile.update(preset=PRESET, **fees)
    spec = SimpleNamespace(symbol=symbol, tick_size=D(item["tickSize"]), quantity_step=D(item["qtyStep"]),
                           minimum_quantity=D(item["minQty"]), minimum_notional=D(item["minNotional"]))
    frame = pd.DataFrame([last[t] for t in times], columns=["open","high","low","close","volume"],
                         index=pd.to_datetime(times,unit="ms",utc=True), dtype=float)
    first = times[warm]
    model, events = evaluate_signal(symbol, {}, frame, first, profile)
    scope = [venue, item["revision"], route["revision"], catalogs.digest(profile), symbol]
    events = {t:(action, catalogs.digest([scope, event])) for t,(action,event) in events.items()}
    def prices(rows):
        return {t:(rows[t][0], rows[t][3]) for t in times}
    ledger = simulate((prices(last), prices(mark), funding, interval), events, spec, first, end,
                      STEP, profile, scope=scope)
    return dict(status="evaluated" if ledger["ledger_complete"] else "incomplete", coverage=summary,
                model=model.name, signalCount=len(events), signals=events, costs=fees, ledger=ledger,
                fundingIntervalMs=interval, clock="historical_next_open", availability="reconciled",
                execution="source_simulated_without_depth", sourceDataHash=catalogs.digest(raw))


def studies(universes, archive, plan, at):
    """One immutable result per source and separate books per listing, including ineligible inputs."""
    link()
    from native_contract import PRESET, check
    required = {"preset","nativeStrategy","exitMode","initialCapitalUsdt","minProfitFactorExclusive",
                "maxDrawdownPctInclusive","costs","startMs","endMs"}
    if (set(plan) != required or plan["preset"] != PRESET or archive["schema"] != 1
            or not 0 < D(str(plan["initialCapitalUsdt"])) < D("1e20")
            or not 0 <= D(str(plan["maxDrawdownPctInclusive"])) <= 100
            or not 0 <= D(str(plan["minProfitFactorExclusive"])) < D("1e20")):
        raise ValueError("stock_unsupported_native_plan")
    check(plan["nativeStrategy"], plan["exitMode"])
    results = []
    for u in universes:
        stocks.validate(u)
        if "crypto" in u:
            raise ValueError("Use o Factory Paper Bybit para uma campanha conjunta de cripto e ações.")
        if u["mode"] != "paper" or u["asOfMs"] > at:
            raise ValueError("stock_study_only")
        records = {}
        for symbol in u["symbols"]:
            route = stocks.route(u, symbol)
            data = archive.get(u["source"], {}).get(symbol)
            try:
                result = _study(route, data, plan, at) if data else dict(status="stock_missing_history")
            except (KeyError, ValueError, TypeError, ArithmeticError, IndexError) as exc:
                result = dict(status="unavailable", reason=str(exc)[:160])
            records[symbol] = dict(result, stockRoute=route)
        study = dict(schema=1, source=u["source"], revision=u["revision"], atMs=at, authorization="none",
                     engine="AlgoMaker", version=version("mm-engine"), plan=plan, records=records,
                     exclusions=u["exclusions"])
        results.append(dict(study, studyId=catalogs.digest(study)))
    return results


def register(root, universes, archive, plan, at):
    """Registration stores frozen inputs, without touching wallet state or scheduling work."""
    if not universes or any(stocks.validate(u)["mode"] != "paper" or u["accountId"] is not None
                            for u in universes):
        raise ValueError("Somente simulações independentes, sem conta vinculada.")
    return catalogs.save_document(root, "native_inputs", dict(
        schema=1, universes=universes, archive=archive, plan=plan, atMs=at))


def run_registered(root, key, now):
    data = catalogs.document(root, "native_inputs", key)
    if data["schema"] != 1 or data["atMs"] > now:
        raise ValueError("Estudo indisponível neste instante.")
    universes = data["universes"]
    reports = studies(universes, data["archive"], data["plan"], data["atMs"])
    lines = ["Estudo histórico independente · LAST 15m · reinvestimento 1× · execução simulada na origem.",
             "Sem campanha, execução em conta ou autorização Live."]
    for result in reports:
        source = result["source"]
        ref = catalogs.save_document(root,"native_results",result)
        plan = result["plan"]
        lines.append(f"{source} · AlgoMaker {result['version']} · {plan['initialCapitalUsdt']} USDT "
                     f"· {_instant(plan['startMs']).isoformat()} a {_instant(plan['endMs']).isoformat()} · recibo {ref}")
        evaluated = 0
        for symbol, row in result["records"].items():
            if row["status"] == "evaluated":
                ledger = row["ledger"]
                evaluated += 1
                lines.append(f"{symbol} · {row['coverage']['validBars']} barras, "
                             f"{row['coverage']['warmupBars']} de aquecimento · sinais {row['signalCount']} "
                             f"· operações {ledger['trades']} · patrimônio {ledger['final_equity']} USDT")
            else:
                detail = row.get("reason", row["status"])
                lines.append(f"{symbol} · " + ("Histórico ausente" if detail == "stock_missing_history" else detail))
        lines.append(f"{evaluated} de {len(result['records'])} avaliados. Liquidez histórica sem profundidade.")
    return dict(message="\n".join(lines), stockStudies=universes, authorization="none")


def request_registered(root, key, now):
    """Only content-addressed market data crosses into the installed strategy interpreter."""
    from .databank import motor_python
    syfra = Path(__file__).resolve().parents[1]
    paths = [quantinsight_root() / "src", WORKER / "factory", WORKER, syfra]
    if os.getenv("QI_EXTRA_PACKAGES"):
        paths.append(Path(os.environ["QI_EXTRA_PACKAGES"]))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str,paths)), OPENBLAS_NUM_THREADS="1",
               OMP_NUM_THREADS="1", QUANTINSIGHT_ROOT=str(quantinsight_root()))
    try:
        child = subprocess.run([motor_python(), "-B", "-m", "research.stock_native", "--state-dir",
                                str(Path(root).resolve()), "--run-input", key, "--as-of-ms", str(now)],
                               cwd=syfra, env=env, check=True, timeout=180, capture_output=True)
        result = json.loads(child.stdout)
        if result.get("authorization") != "none" or not result.get("stockStudies"):
            raise ValueError()
        return result
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("Confira a referência local, o relógio, a composição e as dependências do "
                         "AlgoMaker e da Lite com research.stock_native --run-input.") from exc


def main():
    parser = argparse.ArgumentParser(description="Estudo independente sobre arquivos locais de perpétuos de ações.")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--selection", help="Somente classe, fontes e símbolos")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--as-of-ms", type=int, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--register", action="store_true", help="Guardar insumos para /pesquisa")
    mode.add_argument("--run-input", help="SHA-256 dos insumos registrados")
    args = parser.parse_args()
    if args.run_input:
        result = run_registered(args.state_dir,args.run_input,args.as_of_ms)
    else:
        choices = stocks.intent([args.selection or ""])
        if not choices or not args.archive or not args.plan:
            parser.error("Informe --selection com a classe de ações, --archive e --plan.")
        target = dict(venue="paper",accountId=None)
        universes = [stocks.resolve(args.state_dir,c,target,args.as_of_ms) for c in choices]
        with gzip.open(args.archive,"rt",encoding="utf-8") as stream:
            archive = json.load(stream)
        plan = json.loads(args.plan.read_bytes())
        if args.register:
            key = register(args.state_dir, universes, archive, plan, args.as_of_ms)
            label = "de ações" if universes[0]["assetClass"] == catalogs.ASSET else "TradFi"
            result = dict(command=f"/pesquisa Perpétuos {label}. Estudo nativo offline " + key)
        else:
            result = studies(universes, archive, plan, args.as_of_ms)
    print(catalogs.wire(result).decode())


if __name__ == "__main__":
    main()
