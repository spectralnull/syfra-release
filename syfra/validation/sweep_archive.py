"""Read-only adapter for the local V6 export. All source-specific assumptions live here."""
import csv
import gzip
import hashlib
import io
import json
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal as D
from fractions import Fraction
from types import SimpleNamespace

from .experiment import Unsupported
from .sources import ROOT, digest, unique

ARCHIVE = ROOT / ".state/validacao-v6"
MANIFEST = "report/checksums.csv"
ALLOWED = re.compile(
    r"(?:report/checksums\.csv|audit/(?:market|catalogue-days|contract_specs|receipts)\.csv|"
    r"wallet/r3/v6a-PF-(?:matched|observed)-fixed\.json\.gz|"
    r"selection/r[123]/(?:frozen\.json|train\.csv|training_coverage\.csv)|"
    r"report/r[123]/(?:events|forward|forward_coverage)\.csv|"
    r"(?:market|signals)/[A-Za-z0-9_-]+\.json\.gz|wallet/r[123]/v6a-(?:PF|3R)-ideal-fixed\.json\.gz)"
)


class Inconsistent(ValueError):
    """Only constant, public invariant labels may be recorded."""


def require(condition, label):
    if not condition:
        raise Inconsistent(label)


def permitted(path):
    return path.is_relative_to(ARCHIVE) and bool(ALLOWED.fullmatch(path.relative_to(ARCHIVE).as_posix()))


def read(name, expected):
    path = ARCHIVE / name
    require(permitted(path) and path.resolve() == path, "caminho de histórico inválido")
    if not path.is_file():
        raise Unsupported("exportação histórica incompleta")
    require(path.stat().st_size <= 8 << 20, "entrada excede orçamento")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, "hash da fonte histórica divergente")
    if name.endswith(".csv"):
        return list(csv.DictReader(io.StringIO(raw.decode())))
    if name.endswith(".gz"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read((16 << 20) + 1)
        require(len(raw) <= 16 << 20, "expansão excessiva")
    return json.loads(raw, object_pairs_hook=unique)


def index(rows, key):
    rows = list(rows)
    result = {row[key]: row for row in rows}
    require(len(result) == len(rows), "chave repetida na fonte")
    return result


def millis(stamp):
    dt = datetime.fromisoformat(stamp)
    require(dt.tzinfo is not None, "relógio sem fuso")
    return int(dt.timestamp() * 1000)


def load_round(n, hashes, model):
    folder = f"selection/r{n}/"
    def fetch(path):
        return read(path, hashes[path])
    frozen = fetch(folder + "frozen.json")
    start, cut, end = (millis(frozen[k]) for k in ("start", "cut", "end_exclusive"))
    require(start < cut < end and frozen["round"] == n and frozen["interval"] == "[start,end)",
            "intervalo de formação ou avaliação inválido")
    require(frozen["training_sha256"] == hashes[folder + "train.csv"] and
            frozen["coverage_sha256"] == hashes[folder + "training_coverage.csv"], "formação não congelada")
    training = index(fetch(folder + "training_coverage.csv"), "symbol")
    train = [r for r in fetch(folder + "train.csv") if r["version"] == model]
    index(train, "id")
    by_contract = defaultdict(list)
    for r in train:
        coverage = training[r["symbol"]]
        require(int(coverage["start_ms"]) == start and int(coverage["end_ms"]) == cut, "formação fora do corte")
        require(r["complete"] in ("True", "False") and r["pass_factory"] in ("True", "False")
                and (r["floor_0"] == "pass") == (r["pass_factory"] == "True")
                and (r["complete"] == "True" or r["pass_factory"] == "False"), "elegibilidade inválida")
        by_contract[r["symbol"]].append(r)
    ranking = sorted((r for r in train if r["pass_factory"] == "True"),
                     key=lambda r: (-Fraction(r["gains"]) / Fraction(r["losses"]), r["id"]))
    require([r["id"] for r in ranking] == [r["id"] for r in frozen["rankings"][model]], "lista congelada divergente")
    # Freeze the ex-ante cohort before reading any later outcome.
    selection = digest(sorted([r["id"], r["floor_0"], r["trades"], r["gains"], r["losses"]] for r in train))
    folder_after = f"report/r{n}/"
    coverage = index(fetch(folder_after + "forward_coverage.csv"), "symbol")
    require(training.keys() == coverage.keys() == by_contract.keys(), "universo divergente")
    for c in coverage.values():
        require(int(c["start_ms"]) == cut and int(c["end_ms"]) == end, "avaliação fora do corte")
    events = defaultdict(dict)
    for event in fetch(folder_after + "events.csv"):
        if event["a"] != "True":
            continue
        sym, t = event["symbol"], int(event["t"])
        require(sym in coverage and cut <= t < end and event["side"] in ("long", "short")
                and t not in events[sym] and event["valid"] == "True", "evento fora do corte ou repetido")
        events[sym][t] = 1 if event["side"] == "long" else -1
    archived = index((r for r in fetch(folder_after + "forward.csv") if r["version"] == model), "id")
    require(set(archived) == {r["id"] for r in ranking}, "aprovadas sem avaliação correspondente")
    return SimpleNamespace(n=n, start=start, cut=cut, end=end, profile=frozen["terms"], model=frozen["compiled"],
                           frozen=hashes[folder + "frozen.json"], selection=selection, by_contract=by_contract,
                           coverage=coverage, events=events, archived=archived)


def market(raw, spec):
    sym = spec["symbol"]
    require(raw["symbol"] == sym, "identidade do contrato divergente")
    instrument = SimpleNamespace(symbol=sym, interval=int(spec["interval"]), launch=int(spec["launch"]),
                                 **{k: D(spec[k]) for k in ("tick_size", "quantity_step", "minimum_quantity", "minimum_notional")})
    return SimpleNamespace(spec=instrument, raw=raw)


def simulate(data, window, rule, offset=0):
    from paper_replay import simulate_paper
    from research.sweep_validation.audit import EXITS

    sym = data.spec.symbol
    c = window.coverage[sym]
    start, end = max(window.cut, data.spec.launch), window.end
    if c["status"] != "ok":
        return dict(missing=c["status"])
    require(int(c["first_ms"]) == start and len(window.events[sym]) == int(c["v6a"]),
            "cobertura de eventos divergente")
    if rule["exit"] not in EXITS:
        raise Unsupported("saída sem adaptador de replay")
    if getattr(data, "active", None) != window.n:
        # Slice all three series before replay. No quotes from a later window reach the simulator.
        def series(name):
            return ((int(t), v) for t, v in data.raw[name].items() if start <= int(t) < end)
        last = {t: tuple(map(D, x)) for t, x in series("last")}
        prices = {t: (x[0], x[3]) for t, x in last.items()}
        marks = {t: (D(x[0]), D(x[3])) for t, x in series("mark")}
        rates = {t: D(x) for t, x in series("funding")}
        data.markets = (prices, marks, rates, data.spec.interval)
        data.extrema = {t: (x[1], x[2]) for t, x in last.items()}
        data.active = window.n
    hold = EXITS[rule["exit"]]
    return simulate_paper(data.markets, data.extrema, window.events[sym], data.spec, start, end,
                          profile=window.profile, hold=hold + offset if offset else hold)


def replay(data, window, rule, operations):
    from market import STEP

    sym = data.spec.symbol
    start, end = max(window.cut, data.spec.launch), window.end
    ledger = simulate(data, window, rule)
    if "missing" in ledger:
        return ledger
    if not ledger["ledger_complete"]:
        return dict(missing="ledger-incomplete")
    trades = ledger["trade_ledger"]
    opened = ledger["position_at_last_mark"]
    totals = dict(gross=D(0), fees=D(0), funding=D(0), net=D(0), closed=D(0), mark=D(0))
    for item in trades + ([opened] if opened else []):
        closed = "exit_ms" in item
        finish = item["exit_ms"] if closed else item["mark_as_of_ms"]
        signal, entry = item["signal_bar_open_ms"], item["entry_ms"]
        require(start <= signal and signal in window.events[sym] and signal + STEP <= entry <= finish
                and (finish < end if closed else finish == end), "execução não causal")
        gross = D(item["signed_quantity"]) * (D(item["exit" if closed else "mark"]) - D(item["entry"]))
        fees = D(item["entry_fee"]) + D(item.get("exit_fee", "0"))
        funding = D(item["funding" if closed else "posted_funding_usdt"])
        net = D(item["net_usdt" if closed else "net_marked_usdt"])
        require(fees >= 0 and gross - fees + funding == net, "taxas ou funding divergentes")
        totals["gross"] += gross
        totals["fees"] += fees
        totals["funding"] += funding
        totals["net"] += net
        totals["closed" if closed else "mark"] += net
        operations(dict(unit="trade" if closed else "position", window=window.n, strategy=rule["id"],
                        signal=signal, available=signal + STEP, entry=entry, end=finish, gross=gross,
                        fees=fees, funding=funding, net=net, receipt=item))
    require(totals["net"] == D(ledger["final_equity"]) - D(str(window.profile["initialCapitalUsdt"]))
            and totals["funding"] == D(ledger["net_funding_usdt"]), "equity sem reconciliação")
    if rule["id"] in window.archived:
        old = window.archived[rule["id"]]
        require(old["complete"] == "True" and len(trades) == int(old["trades"])
                and all(D(old[k]) == totals[k] for k in ("closed", "mark", "fees", "funding", "net")),
                "resultado aprovado divergente do arquivo")
    return dict(**{k: str(v) for k, v in totals.items()}, trades=len(trades), opened=int(bool(opened)))


def ingest(p, source, writers):
    hashes = {k: v["sha256"] for k, v in index(read(MANIFEST, source), "file").items()}
    def audit(name):
        path = "audit/" + name + ".csv"
        return read(path, hashes[path])
    markets = index(audit("market"), "symbol")
    specs = index(audit("contract_specs"), "symbol")
    catalog = audit("catalogue-days")
    rounds = [load_round(n, hashes, "v6a") for n in p["rounds"]]
    require(all(x.end <= y.cut for x, y in zip(rounds, rounds[1:])), "avaliações sobrepostas")
    windows = []
    for w in rounds:
        require(markets.keys() == specs.keys() == w.by_contract.keys(), "universo ou série ausente")
        windows.append(dict(window=w.n, start=w.start, cut=w.cut, end=w.end, frozen=w.frozen,
                            selectedHash=w.selection, compiled=w.model, profileHash=digest(w.profile),
                            catalogDays=sum(bool(row["as_of_catalog"]) for row in catalog
                                            if int(row["round"]) == w.n and row["phase"] == "evaluation")))
    panel = []
    for sym, m in sorted(markets.items()):
        raw = read("market/" + sym + ".json.gz", m["sha256"])
        data = market(raw, specs[sym])
        for w in rounds:
            for r in w.by_contract[sym]:
                item = dict(unit="strategy-period", window=w.n, contract=sym, strategy=r["id"], exit=r["exit"],
                            available=w.cut, end=w.end, eligible=r["complete"] == "True", approved=r["pass_factory"] == "True",
                            reason=r["floor_0"], trainingTrades=int(r["trades"] or 0), gains=r["gains"], losses=r["losses"],
                            profitFactor=r["profit_factor"], drawdown=r["dd_pct"], marketHash=m["sha256"])
                if item["eligible"]:
                    item["result"] = replay(data, w, r, writers["operations"])
                writers["panel"](item)
                panel.append(item)
    return panel, windows, rounds, hashes, dict(contracts=len(markets),
                last=sum(int(r["last"]) for r in markets.values()), mark=sum(int(r["mark"]) for r in markets.values()),
                funding=sum(int(r["funding"]) for r in markets.values()),
                unresolvedSpecs=sum(bool(r["unresolved"]) for r in specs.values()))



def monitor(rounds, hashes, write):
    """Compare two archived Paper decisions per opportunity, accounting for open marks."""
    reports, first = [], None
    for w in rounds:
        arms, admissions, opportunities = {}, {}, {}
        for name, policy in (("base", "PF"), ("candidate", "3R")):
            path = f"wallet/r{w.n}/v6a-{policy}-ideal-fixed.json.gz"
            wallet = read(path, hashes[path])
            s = wallet["summary"]
            require(s["frozen_sha256"] == w.frozen and s["round"] == w.n and s["version"] == "v6a"
                    and s["policy"] == policy and s["sizing"] == "fixed" and s["clock"] == "ideal"
                    and not wallet["failures"] and not s["issues"], "carteira incompatível ou incompleta")
            admitted, offered = {}, {}
            for attempt in wallet["attempts"]:
                event, label = attempt["event_id"], attempt["exit"]
                require(w.cut <= attempt["bar_end_ms"] <= attempt["received_ms"] <= attempt["decision_ms"] < w.end
                        and attempt["quote_ms"] <= attempt["decision_ms"], "relógio do Monitor inválido")
                require((event, label) not in offered, "oportunidade duplicada no Monitor")
                offered[event, label] = attempt["bar_end_ms"]
                if attempt["result"] == "admitted":
                    require(event not in admitted, "admissão duplicada")
                    admitted[event] = label
                write(dict(unit="opportunity", arm=name, window=w.n, **attempt))
            opportunities[name], admissions[name] = offered, admitted
            filled = {}
            for trade in wallet["closed"] + wallet["opened"]:
                event = trade["event_id"]
                require(event not in filled and w.cut <= trade["received_ms"] <= trade["decision_ms"]
                        <= trade["entry_ms"] <= trade.get("close_ms", w.end - 1) < w.end, "operação inválida")
                filled[event] = trade["exit"]
                if "close_ms" in trade:
                    move = D(trade["exit_price"]) - D(trade["entry_price"])
                    pnl = move * D(trade["qty"]) * (1 if trade["side"] == "long" else -1)
                    require(pnl - D(trade["fees"]) + D(trade["funding"]) == D(trade["net"]), "taxa do Monitor divergente")
                write(dict(unit="trade" if "close_ms" in trade else "position", arm=name, window=w.n, **trade))
            require(filled == admitted and len(admitted) == s["admitted"], "admissões sem operação")
            closed = sum(D(t["net"]) for t in wallet["closed"])
            marked = sum(D(t["net"]) for t in wallet["opened"])
            require(closed == D(s["closed"]) and marked == D(s["open_net"])
                    and closed + marked == sum(map(D, wallet["daily"])) == D(s["net"]), "saldo do Monitor inválido")
            arms[name] = {k: s[k] for k in ("policy", "net", "closed", "open_net", "fees", "funding", "admitted",
                          "trades", "slot_occupancy_pct", "peak_margin", "dd_pct")}
            arms[name]["digest"] = hashes[path]
            write(dict(unit="portfolio", arm=name, window=w.n, **arms[name]))
            for day, net in enumerate(wallet["daily"]):
                write(dict(unit="period", arm=name, window=w.n, day=day, net=net))
        require(opportunities["base"] == opportunities["candidate"], "oportunidades não comparáveis")
        times = {event: t for (event, _), t in opportunities["base"].items()}
        changed = sorted((t, e) for e, t in times.items() if admissions["base"].get(e) != admissions["candidate"].get(e))
        if changed and first is None:
            t, event = changed[0]
            first = dict(id=event, at=t, window=w.n, **{k: dict(strategy=a.get(event, "unfilled")) for k, a in admissions.items()})
        reports.append(dict(window=w.n, opportunities=len(times), attempts=len(opportunities["base"]),
                            changed=len(changed), delta=str(D(arms["candidate"]["net"]) - D(arms["base"]["net"])), **arms))
    return dict(windows=reports, firstDifference=first, changed=sum(w["changed"] for w in reports),
                receiptCoverage=receipt_coverage(rounds[-1], hashes, write),
                delta=str(sum(D(w["delta"]) for w in reports)), producer="research.sweep_validation.portfolio.wallet",
                limitation="Monitor Paper arquivado com relógio ideal e capital reiniciado por janela.")


def receipt_coverage(w, hashes, write):
    path = "audit/receipts.csv"
    receipts = index(read(path, hashes[path]), "source")["paper"]
    counts = {k: int(receipts[k]) for k in ("timely", "matched", "late", "unavailable", "no_receipt", "base_changed")}
    require(counts["timely"] == counts["matched"] + counts["unavailable"] + counts["base_changed"],
            "cobertura de recibos divergente")
    ids, arms = {}, {}
    for clock in ("matched", "observed"):
        path = f"wallet/r3/v6a-PF-{clock}-fixed.json.gz"
        doc = read(path, hashes[path])
        s = doc["summary"]
        require(s["clock"] == clock and s["frozen_sha256"] == w.frozen and not s["issues"]
                and s["policy"] == "PF" and sum(map(D, doc["daily"])) == D(s["net"]), "recorte Paper inválido")
        ids[clock] = set()
        for row in doc["attempts"]:
            require(w.cut <= row["bar_end_ms"] <= row["received_ms"] <= row["decision_ms"]
                    <= row["quote_ms"] < w.end, "cotação de preenchimento anterior à decisão")
            ids[clock].add((row["event_id"], row["exit"]))
            write(dict(unit="opportunity", arm=clock, window=w.n, **row))
        arms["matchedControl" if clock == "matched" else clock] = dict(trades=s["trades"], net=s["net"], digest=hashes[path])
    require(ids["matched"] == ids["observed"], "eventos divergentes no teste de atraso")
    return dict(**counts, events=counts["timely"] + counts["no_receipt"] + counts["late"], **arms,
                limitation="Horários Paper arquivados, execução simulada no subconjunto pareado da última janela.")
