"""Ordered, virtual, multi-timeframe member books. No exchange client here."""

from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_DOWN
import hashlib
import json


ZERO = D(0)


def amount(n):
    x = D(str(n))
    if not x.is_finite():
        raise ValueError("Valor não finito.")
    return x


def positive(n):
    x = amount(n)
    if x <= 0:
        raise ValueError("Unidade, preço ou capital inválido.")
    return x


def quote(risk, price, instrument, policy, native_qty=None):
    price = positive(price)
    if instrument["currency"] != "USDT" or positive(instrument["multiplier"]) != 1:
        raise ValueError("Unidade ou multiplicador sem equivalência.")
    step = positive(instrument["step"])
    if risk["sizing"] == "fixed_lots":
        raw = positive(risk["fixed_lots"])
        if policy["sizing"] == "proportional":
            raw = raw * positive(policy["capital"]) / positive(policy["reference"])
        if risk.get("crypto_max_volume") is not None:
            raw = min(raw, positive(risk["crypto_max_volume"]))
    elif risk["sizing"] == "fixed_quote":
        raw = positive(risk["fixed_quote"]) / price
    elif native_qty is not None and policy["sizing"] == "original":
        raw = positive(native_qty)
    else:
        raise ValueError("Dimensionamento dinâmico requer nova simulação nativa.")
    qty = (raw / step).to_integral_value(rounding=ROUND_DOWN) * step
    nominal = qty * price
    reason = (
        "minQty"
        if qty < positive(instrument["minimum"])
        else "minNotional"
        if nominal < amount(instrument["minValue"])
        else "maxQty"
        if qty > positive(instrument["maximum"])
        else None
    )
    return dict(
        requested=raw,
        qty=qty,
        rounding=raw - qty,
        nominal=nominal,
        margin=nominal / positive(policy["leverage"]),
        lot=step,
        minQty=instrument["minimum"],
        minValue=instrument["minValue"],
        reason=reason,
    )


def events(member, report):
    # Split before replay. Entry never sees the exit reason, P&L, holding time or future costs.
    key = member["key"]
    for t in report["trades"]:
        if t.get("partials"):
            raise ValueError("Faltam fills das saídas parciais.")
        entry = t["entry_time"]
        eid = f"{key}/{entry}/{t['side']}"
        yield dict(
            at=entry,
            kind="open",
            key=key,
            event=eid,
            side=t["side"],
            price=t["entry_price"],
            qty=t["qty"],
            execution=t["entry_exec"],
        )
        if t["reason"] != "eof":
            at = t["exit_time"]
            if t["reason"] not in ("signal", "reverse", "reversal") or at == entry:
                at += member["step"]
            yield dict(
                at=at,
                kind="close",
                key=key,
                event=eid,
                price=t["exit_price"],
                reason=t["reason"],
                execution=t["exit_exec"],
            )


def grouped(book):
    result = {}
    for key, p in sorted(book.items()):
        label = p["symbol"] + "/" + p["side"]
        g = result.setdefault(
            label,
            dict(qty=ZERO, notional=ZERO, margin=ZERO, members=[], funding=ZERO, fee=ZERO, openPnl=ZERO),
        )
        g["members"].append(key)
        for field in ("qty", "margin", "funding", "fee"):
            g[field] += p[field]
        g["notional"] += p["entry"] * p["qty"]
        g["openPnl"] += p["signed"] * (p["mark"] - p["entry"])
        g["average"] = g["notional"] / g["qty"]
    return result


def identity(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, default=str, allow_nan=False).encode()).hexdigest()


class Wallet:
    def __init__(self, revision, terms, account, policy=None):
        self.policy = policy or revision["policy"]
        self.scope = identity([account, revision["revision"], self.policy])
        self.terms = terms
        self.members = {
            m["key"]: m for m in revision["members"] if m["index"] not in self.policy["exclude"]
        }
        self.cash = self.peak = positive(self.policy["capital"])
        self.dd = self.peak_margin = self.fees = self.funding = ZERO
        self.positions = {}
        self.admitted = Counter()
        self.rejected = defaultdict(Counter)
        self.closed = defaultdict(list)
        self.first = {}
        self.cursor = 0
        self.mode = "running"
        self.journal = []

    def equity(self):
        return self.cash + sum(
            (p["signed"] * (p["mark"] - p["entry"]) for p in self.positions.values()), ZERO
        )

    def reserve(self):
        return sum((p["margin"] + p["reserve"] for p in self.positions.values()), ZERO)

    def mark(self, at, feed):
        for p in self.positions.values():
            prices, rates = feed[p["symbol"]]
            if at not in prices:
                raise ValueError("Sem MARK para reconciliar exposição aberta.")
            p["mark"] = positive(prices[at])
            cost = p["signed"] * p["mark"] * rates.get(at, ZERO)
            self.cash -= cost
            self.funding += cost
            p["funding"] += cost

    def leg(self, e, now):
        key = e["key"]
        m = self.members[key]
        symbol = m["symbol"]
        price = positive(e["price"])
        costs = m["costs"]
        rate = amount(costs[e["execution"] + "_fee"])
        if not 0 <= rate < 1:
            raise ValueError("Taxa inválida.")
        p = self.positions.get(key)
        if e["kind"] == "close":
            if not p or p["event"] != e["event"]:
                return
            self.positions.pop(key)
            gross = p["signed"] * (price - p["entry"])
            fee = price * p["qty"] * rate
            self.cash += gross - fee
            self.fees += fee
            self.closed[key].append(
                dict(
                    at=e["at"],
                    event=e["event"],
                    gross=gross,
                    fee=p["fee"] + fee,
                    funding=p["funding"],
                    net=gross - fee - p["fee"] - p["funding"],
                    reason=e["reason"],
                )
            )
            self.journal.append(dict(**e, filled=p["qty"], fee=fee))
            return
        q = quote(m["rules"]["risk"], price, self.terms[symbol], self.policy, e["qty"])
        self.first.setdefault(key, dict(price=price, **q))
        fee = rate * q["nominal"]
        reserve = max(amount(costs["taker_fee"]), amount(costs["maker_fee"])) * q["nominal"]
        reason = (
            self.mode
            if self.mode != "running"
            else "expired"
            if now - e["at"] > self.policy["maxAgeMs"]
            else "alreadyOpen"
            if p
            else q["reason"]
            or (
                "margin"
                if q["margin"] + fee + reserve > min(self.cash, self.equity()) - self.reserve()
                else None
            )
        )
        if reason:
            self.rejected[key][reason] += 1
            self.journal.append(dict(**e, rejected=reason))
            return
        self.cash -= fee
        self.fees += fee
        self.admitted[key] += 1
        self.positions[key] = dict(
            symbol=symbol,
            event=e["event"],
            qty=q["qty"],
            side=e["side"],
            signed=q["qty"] * (1 if e["side"] == "long" else -1),
            entry=price,
            mark=price,
            margin=q["margin"],
            reserve=reserve,
            fee=fee,
            funding=ZERO,
        )
        self.journal.append(dict(**e, filled=q["qty"], fee=fee))

    def tick(self, at, batch, feed, now):
        if at <= self.cursor:
            return
        if now < at or any(e["at"] != at or e.get("available", at) > now for e in batch):
            raise ValueError("Evento futuro ou ainda indisponível.")
        self.mark(at, feed)
        # Existing legs settle first. Then original membership order, independent of worker latency.
        seen = set()
        opened = {e["event"] for e in batch if e["kind"] == "open"}

        def priority(e):
            # A protective exit on the opening bar belongs AFTER its own new fill.
            phase = 1 if e["kind"] == "open" else 2 if e["event"] in opened else 0
            return phase, self.members[e["key"]]["index"], e["event"]

        for e in sorted(batch, key=priority):
            token = (e["event"], e["kind"])
            if token not in seen:
                self.leg(e, now)
                seen.add(token)
        equity = self.equity()
        self.peak = max(self.peak, equity)
        self.dd = max(self.dd, (self.peak - equity) * 100 / self.peak)
        self.peak_margin = max(self.peak_margin, self.reserve())
        self.cursor = at

    def replay(self, rows, feed, through, now=None):
        batches = defaultdict(list)
        for e in rows:
            if self.cursor < e["at"] <= through:
                batches[e["at"]].append(e)
        times = set(batches)
        for prices, _ in feed.values():
            times.update(t for t in prices if self.cursor < t <= through)
        for at in sorted(times):
            self.tick(at, batches.get(at, ()), feed, at if now is None else now)

    def checkpoint(self):
        return dict(
            scope=self.scope,
            cursor=self.cursor,
            mode=self.mode,
            cash=self.cash,
            peak=self.peak,
            dd=self.dd,
            peak_margin=self.peak_margin,
            fees=self.fees,
            funding=self.funding,
            positions=self.positions,
            admitted=self.admitted,
            rejected=self.rejected,
            closed=self.closed,
            first=self.first,
        )

    def restore(self, snapshot):
        if snapshot["scope"] != self.scope:
            raise ValueError("Outra carteira ou revisão.")
        self.mode = snapshot["mode"]
        self.cursor = snapshot["cursor"]
        for k in ("cash", "peak", "dd", "peak_margin", "fees", "funding"):
            setattr(self, k, amount(snapshot[k]))
        self.positions = {
            k: {
                f: amount(v)
                if f in ("qty", "signed", "entry", "mark", "margin", "reserve", "fee", "funding")
                else v
                for f, v in p.items()
            }
            for k, p in snapshot["positions"].items()
        }
        self.admitted = Counter(snapshot["admitted"])
        self.rejected = defaultdict(Counter, {k: Counter(v) for k, v in snapshot["rejected"].items()})
        self.closed = defaultdict(
            list,
            {
                k: [
                    {f: amount(v) if f in ("gross", "fee", "funding", "net") else v for f, v in t.items()}
                    for t in trades
                ]
                for k, trades in snapshot["closed"].items()
            },
        )
        self.first = {
            k: {
                f: amount(v)
                if f in ("requested", "qty", "rounding", "nominal", "margin", "lot", "price")
                else v
                for f, v in row.items()
            }
            for k, row in snapshot["first"].items()
        }
        self.reconcile()

    def reconcile(self):
        net = sum((t["net"] for trades in self.closed.values() for t in trades), ZERO)
        open_cost = sum((p["fee"] + p["funding"] for p in self.positions.values()), ZERO)
        if abs(self.cash - positive(self.policy["capital"]) - net + open_cost) > D("1e-12"):
            raise ValueError("Divergência entre caixa e livros virtuais.")

    def report(self):
        self.reconcile()
        gross = sum((abs(p["signed"]) * p["mark"] for p in self.positions.values()), ZERO)
        net = defaultdict(lambda: ZERO)
        for p in self.positions.values():
            net[p["symbol"]] += p["signed"] * p["mark"]
        return dict(
            scope=self.scope,
            cursor=self.cursor,
            capital=self.policy["capital"],
            sizing=self.policy["sizing"],
            admitted=sum(self.admitted.values()),
            members=len(self.admitted),
            first=self.first,
            rejected=sum((c for c in self.rejected.values()), Counter()),
            byMember=self.admitted,
            closed=sum(map(len, self.closed.values())),
            cash=self.cash,
            equity=self.equity(),
            ddPct=self.dd,
            positions=self.positions,
            contracts=grouped(self.positions),
            gross=gross,
            net=dict(net),
            peakMargin=self.peak_margin,
            fees=self.fees,
            funding=self.funding,
            openPnl=self.equity() - self.cash,
            mode=self.mode,
        )
