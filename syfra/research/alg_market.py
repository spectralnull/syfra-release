"""Offline public Bybit captures. Only completed contiguous LAST buckets can reach a model."""

import gzip
import hashlib
import json
from contextvars import ContextVar
from decimal import Decimal
from pathlib import Path
from .alg_contract import DAY
from .journal import ResearchError

STEP = 900000
public_read = ContextVar("alg_public_read", default=False)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def public_capture(base, symbols, sample, requested_end=None):
    # Never read account data, result selections, wallets or credentials.
    candidates = []
    for glob in (
        "campaigns/*/public_data",
        "account-runtimes/paper/campaigns/*/public_data",
        "account-runtimes/*/*/*/campaigns/*/public_data",
        "alg-market/*/public_data",
    ):
        for folder in Path(base).glob(glob):
            if not folder.parent.joinpath("catalog.json.gz").is_file():
                continue
            first = next(
                (
                    folder / (s + ".json.gz")
                    for s in sorted(symbols)
                    if (folder / (s + ".json.gz")).is_file()
                ),
                None,
            )
            if not first:
                continue
            with gzip.open(first) as f:
                data = json.load(f)
            end = data["to_ms"] // DAY * DAY
            if requested_end:
                end = min(requested_end, end)
            coverage = sum((folder / (s + ".json.gz")).is_file() for s in symbols)
            candidates.append(
                (
                    (
                        coverage == len(symbols),
                        coverage,
                        end >= (requested_end or 0),
                        end - data["from_ms"] >= sample,
                        end,
                        -data["from_ms"],
                        str(folder),
                    ),
                    folder,
                    end,
                )
            )
    if not candidates:
        raise ResearchError(
            "Sem captura pública local. Informe uma captura Bybit LAST, MARK, funding e catálogo.", 422
        )
    _, folder, end = max(candidates)
    catalog = folder.parent / "catalog.json.gz"
    return folder, dict(
        catalog=sha(catalog),
        end=end,
        files={
            s: sha(folder / (s + ".json.gz")) if (folder / (s + ".json.gz")).is_file() else None
            for s in sorted(symbols)
        },
    )


def instruments(folder):
    with gzip.open(folder.parent / "catalog.json.gz") as f:
        meta = json.load(f)
    result = {}
    for page in meta["pages"]:
        for d in page["response"]["result"]["list"]:
            if (
                d.get("contractType") != "LinearPerpetual"
                or d.get("quoteCoin") != "USDT"
                or d.get("status") != "Trading"
            ):
                continue
            lot = d["lotSizeFilter"]
            result[d["symbol"]] = dict(
                step=lot["qtyStep"],
                minimum=lot["minOrderQty"],
                minValue=lot["minNotionalValue"],
                maximum=lot["maxMktOrderQty"],
                tick=d["priceFilter"]["tickSize"],
                multiplier="1",
                currency="USDT",
                asOf=meta["available_at_ms"],
                listed=int(d["launchTime"]),
                fundingMinutes=int(d.get("fundingInterval") or 0),
            )
    return result


def load(folder, symbol, expected):
    import pandas as pd
    import numpy as np

    path = folder / (symbol + ".json.gz")
    if not expected or sha(path) != expected:
        raise ValueError("Captura ausente ou alterada.")
    with gzip.open(path) as f:
        payload = json.load(f)
    if payload["symbol"] != symbol:
        raise ValueError("Símbolo divergente.")

    def records(field):
        seen = {}
        for page in payload[field]:
            result = page["response"]["result"]
            if (
                page["response"]["retCode"] != 0
                or result["category"] != "linear"
                or field != "funding"
                and (result["symbol"] != symbol or "interval=15&" not in page["url"])
            ):
                raise ValueError("Origem ou intervalo da captura divergente.")
            for row in result["list"]:
                if field == "funding" and row["symbol"] != symbol:
                    raise ValueError("Funding de outro símbolo.")
                ts = int(row["fundingRateTimestamp"] if field == "funding" else row[0])
                if seen.setdefault(ts, row) != row:
                    raise ValueError("Revisão conflitante de candle ou funding.")
        return dict(sorted(seen.items()))

    last = records("last")
    marks = records("mark")
    funding = records("funding")
    if not last or not marks or not funding:
        raise ValueError("Série de preço ou funding indisponível.")
    bars = pd.DataFrame(
        list(last.values()), columns=["timestamp", "open", "high", "low", "close", "volume", "turnover"]
    ).astype(float)
    bars.timestamp = bars.timestamp.astype("int64")
    if (
        not np.isfinite(bars.values).all()
        or (bars.timestamp % STEP != 0).any()
        or (bars.timestamp.diff().dropna() != STEP).any()
        or (bars.low <= 0).any()
        or (bars.volume < 0).any()
        or (bars.low > bars[["open", "close"]].min(axis=1)).any()
        or (bars.high < bars[["open", "close"]].max(axis=1)).any()
    ):
        raise ValueError("Série LAST descontínua ou inválida.")
    if last.keys() - marks.keys():
        raise ValueError("Lacuna MARK.")
    prices = {t + STEP: Decimal(marks[t][4]) for t in last}
    rates = {t: Decimal(r["fundingRate"]) for t, r in funding.items()}
    if any(not v.is_finite() or v <= 0 for v in prices.values()) or any(
        not v.is_finite() for v in rates.values()
    ):
        raise ValueError("MARK ou funding inválido.")
    return bars, prices, rates


def aggregate(raw, step):
    import pandas as pd

    if not step or step % STEP or DAY % step:
        raise ValueError("Intervalo incompatível com a captura LAST de 15 minutos.")
    x = raw.copy()
    x.timestamp = x.timestamp // step * step
    g = x.groupby("timestamp", sort=True)
    frame = g.agg(dict(open="first", high="max", low="min", close="last", volume="sum", turnover="sum"))
    frame = frame[g.size() == step // STEP].reset_index()
    frame["datetime"] = pd.to_datetime(frame.timestamp, unit="ms", utc=True)
    return frame


def public_batches(symbols, terms, first, now, read):
    """Fetch up to one day of complete buckets. No strategy, order or account data on the wire."""
    from .alg_monitor import inputs

    last = min(now // STEP * STEP, first + DAY - STEP)
    if first % STEP or first > last or not symbols:
        raise ValueError("Janela pública indisponível.")
    batches = {
        at: dict(market="bybit_api/linear/LAST", at=at, quotes={})
        for at in range(first, last + STEP, STEP)
    }
    for symbol in symbols:
        period = terms[symbol]["fundingMinutes"] * 60000
        if period <= 0 or period % STEP:
            raise ValueError("Periodicidade de funding indisponível.")
        observed = []
        records = {}
        for endpoint in ("kline", "mark-price-kline", "funding/history"):
            funding = endpoint == "funding/history"
            # Settlements are timestamped at the close. The funding endpoint ignores
            # the kline start/end fields and would return an unbounded recent page.
            bounds = dict(startTime=first, endTime=last) if funding else dict(
                start=first - STEP, end=last - 1, interval="15"
            )
            data, sent, received, event = read(endpoint, symbol=symbol, limit=200, **bounds)
            if not last <= sent <= received or event < last or data.get("category") != "linear":
                raise ValueError("Relógio ou categoria da captura pública divergente.")
            observed.append(received)
            if not funding and data.get("symbol") != symbol:
                raise ValueError("Origem pública de outro contrato.")
            items = records[endpoint] = {}
            for row in data["list"]:
                if funding and row["symbol"] != symbol:
                    raise ValueError("Funding de outro contrato.")
                stamp = int(row["fundingRateTimestamp"]) if funding else int(row[0]) + STEP
                if stamp not in batches or stamp in items:
                    raise ValueError("Dados públicos repetidos ou fora da janela.")
                items[stamp] = row
        for at, batch in batches.items():
            rate = records["funding/history"].get(at)
            if (rate is not None) != (at % period == 0):
                raise ValueError("Funding pendente ou intervalo alterado.")
            if at not in records["kline"] or at not in records["mark-price-kline"]:
                raise ValueError("Candle LAST ou MARK pendente.")
            quote = dict(
                symbol=symbol, available=max(observed), last=records["kline"][at][1:6],
                mark=records["mark-price-kline"][at][4], funding=rate["fundingRate"] if rate else "0",
            )
            inputs(symbol, at, quote, quote["available"])
            mark, cost = Decimal(str(quote["mark"])), Decimal(str(quote["funding"]))
            if not mark.is_finite() or mark <= 0 or not cost.is_finite():
                raise ValueError("Marcação pública inválida.")
            batch["quotes"][symbol] = quote
    return batches


def collect(feeds, symbols, terms, first, now):
    import requests
    from monitor.market import public
    from .alg_contract import encode, immutable

    with requests.Session() as session:
        session.trust_env = False

        def read(endpoint, **params):
            token = public_read.set(True)
            try:
                return public(endpoint, session=session, **params)
            finally:
                public_read.reset(token)

        batches = public_batches(symbols, terms, first, now, read)
        # Publish in order. A crash can leave only a complete prefix.
        for stamp, payload in batches.items():
            immutable(feeds / f"{stamp}.json", encode(payload))
