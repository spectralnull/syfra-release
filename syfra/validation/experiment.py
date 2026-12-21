"""A paired, one-slot experiment. Synthetic depth is never a forecast of live fills."""
from decimal import Decimal
from fractions import Fraction
from random import Random
from statistics import mean

from .sources import digest


class Unsupported(ValueError):
    """Safe, constant explanation of an unsupported use of an adapter."""


def select(event, tie):
    from execution.engine import eligible

    account = dict(campaign=event["campaign_id"], boundary=0)
    rows = event["eligible_strategies"]
    at = event["available_at_ms"]
    if tie == "id":
        return eligible(event, account, at)
    if tie != "shortest":
        raise Unsupported("desempate não implementado")
    # Only eligible rows may compete. No outcome, book or future revision is passed here.
    from execution.store import ExecutionError
    allowed = []
    for row in rows:
        try:
            allowed.append(eligible({**event, "eligible_strategies": [row]}, account, at))
        except ExecutionError:
            continue
    return min(allowed, key=lambda r: (-Fraction(r["net_gains_usdt"]) / Fraction(r["net_losses_usdt"]),
                                       r["hold_bars"], r["strategy_id"]))


def reconcile(decision, side, rate):
    """Independent check of both fills, fees and funding in the IOC adapter."""
    qty = Decimal(decision["qty"])
    entry, exit_price = (Decimal(decision[k]) for k in ("entryPrice", "exitPrice"))
    fees = qty * (entry + exit_price) * Decimal(rate)
    gross = qty * (exit_price - entry) * (1 if side == "long" else -1)
    net = gross - fees + Decimal(decision["observedFundingUsdt"])
    if not decision["fundingComplete"] or fees != decision["feesUsdt"] or net != decision["netPnlUsdt"]:
        raise ValueError("divergência de taxas, funding ou resultado líquido")
    return dict(gross=str(gross), fees=str(fees), net=str(net))


def paired(change, component="ranking"):
    from execution.engine import BAR
    from execution.replay import replay
    from execution.tests.test_replay import T, book, config, paired as entry, receipt

    pair = [change[side].get(component, {}) for side in ("base", "candidate")]
    if any({k: v for k, v in row.items() if k not in ("request", "effects", "contract")} !=
           dict(compiled={"tie": row.get("compiled", {}).get("tie")}, data="depth.v1",
                policy="ioc.v1", destination="simulated") for row in pair):
        raise Unsupported("exige par de políticas compatíveis com depth.v1 e ioc.v1")
    policies = [row["compiled"]["tie"] for row in pair]
    cfg = config()
    out = []
    for i, prices in enumerate([(105, 103), (101, 100), (102, 101), (103, 102), (104, 103), (100, 101),
                                (104, 102), (102, 101), (101, 100), (103, 102), (105, 104), (102, 100)]):
        bar = T + i * 20 * BAR
        event = receipt(bar, "long", 16)
        event["eligible_strategies"] += receipt(bar, "long", 8)["eligible_strategies"]
        # Fixed training slice. Materialize accounting observations only after both choices.
        for row in event["eligible_strategies"]:
            row["enrolled_at_ms"] = T - 1
        choices = [select(event, p) for p in policies]
        for p, winner in zip(policies, choices):
            if winner != select({**event, "eligible_strategies": event["eligible_strategies"][::-1]}, p):
                raise ValueError("file order changed decision")
        books = [*entry(bar), dict(kind="funding", venue="bingx", symbol="BTC-USDT", time=bar + BAR,
                                   mark="100", rate="0.001")]
        for hold, price in zip((8, 16), prices):
            books.append(book("bingx", bar + hold * BAR + 20, str(price), str(price + 1)))
        end = bar + 18 * BAR
        cfg["instruments"]["BTCUSDT"]["validUntilMs"] = end
        cfg["fundingCoverage"]["BTC-USDT"] = [bar, end]
        row = dict(receipt=event, observations=books, configHash=digest(cfg), end=end)
        for label, choice in zip(("base", "candidate"), choices):
            result = replay([{**event, "eligible_strategies": [choice]}], books, cfg)["decisions"][0]
            if result["status"] != "closed" or result.get("netPnlUsdt") is None:
                raise Unsupported("liquidação incompleta, sem imputação de zero")
            result["reconciled"] = reconcile(result, event["side"], cfg["takerFeeRate"])
            row[label] = result
        out.append(row)
    return dict(producer="execution.engine.eligible + execution.replay.replay", trace=out,
                firstDifference=next((r["receipt"]["entry_receipt_id"] for r in out if r["base"] != r["candidate"]), None),
                costs=dict(fee=cfg["takerFeeRate"], depth="IOC", funding="observed synthetic", config=cfg),
                limitation="Livros sintéticos independentes, capital reiniciado, uma vaga. Sem fila ou conta real.")


def estimate(rows, protocol, *, field="netPnlUsdt"):
    """Resample whole chronological blocks of paired opportunities, never individual legs."""
    size, n = protocol["block"], len(rows)
    if (type(size) is not int or size < 1 or n != protocol["stop"] or n % size or not n
            or any(r.get(leg, {}).get(field) is None for r in rows for leg in ("base", "candidate"))):
        return dict(outcome="insufficient", reason="cobertura incompleta ou blocos incompletos")
    left, right = ([float(r[leg][field]) for r in rows] for leg in ("base", "candidate"))
    increments = [y - x for x, y in zip(left, right)]
    blocks = [mean(increments[i:i + size]) for i in range(0, n, size)]
    total = sum(map(abs, blocks))
    concentration = max(map(abs, blocks)) / total if total else 0
    result = dict(outcome="insufficient", observations=n, blocks=blocks, effectiveBlocks=len(blocks),
                  meanBase=mean(left), meanCandidate=mean(right), difference=mean(increments),
                  relative=mean(increments) / abs(mean(left)) if mean(left) else None,
                  worst=min(right), withinRisk=min(right) >= -protocol["maxLoss"], concentration=concentration)
    if (len(blocks) < protocol["minimumBlocks"] or len(blocks) < 2 or concentration >= 0.5
            or protocol["attempts"] != 1):
        return dict(**result, reason="amostra pequena, concentração ou busca múltipla sem ajuste")
    rng = Random(protocol["seed"])
    sample = sorted(mean(rng.choices(blocks, k=len(blocks))) for _ in range(2000))
    lo, hi = sample[49], sample[1949]
    result.update(interval95=[lo, hi], method="paired non-overlapping block bootstrap, 2000",
                  assumption="blocos intercambiáveis, independência entre blocos não verificada")
    if hi < -protocol["minimumEffect"]:
        result["outcome"] = "deterioration"
    elif lo > protocol["minimumEffect"] and result["withinRisk"]:
        result["outcome"] = "benefit"
    return result


def experiment(change, component="ranking"):
    from execution.tests.test_replay import T, config
    p = change["protocol"]
    cfg = config()
    required = dict(reference="id", metric="mean-paired-net", unit="USDT/opportunity", fee=cfg["takerFeeRate"],
                    slots=cfg["policy"]["maxPositions"], cut=T, missing="inconclusive", stop=12)
    if (change["kind"] != "synthetic" or change["base"].get(component, {}).get("compiled") != {"tie": "id"}
            or any(p.get(k) != v for k, v in required.items()) or p.get("hypothesis") != "shorter-hold"
            or any(type(p.get(k)) is not int or p[k] < 1 for k in ("attempts", "seed", "minimumBlocks", "block"))
            or any(type(p.get(k)) not in (float, int) or p[k] < 0 for k in ("minimumEffect", "maxLoss"))):
        raise Unsupported("protocolo fora do experimento sintético registrado")
    rows = paired(change, component)["trace"]
    if any(r["receipt"]["bar_end_ms"] < p["cut"] or
           any(s["enrolled_at_ms"] >= p["cut"] for s in r["receipt"]["eligible_strategies"]) for r in rows):
        raise ValueError("training leakage")
    measured = estimate(rows, p)
    measured["doubleFeeDeltaFixedFills"] = str(mean(
        (r["candidate"]["netPnlUsdt"] - r["candidate"]["feesUsdt"]) -
        (r["base"]["netPnlUsdt"] - r["base"]["feesUsdt"]) for r in rows))
    measured["protocol"] = {k: p[k] for k in (*required, "hypothesis", "block", "minimumBlocks", "minimumEffect",
                                               "maxLoss", "attempts", "seed")}
    measured["limitation"] = "Somente demonstração sintética. Nenhuma inferência sobre vantagem real."
    return measured
