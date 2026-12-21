"""BingX portfolio reconciliation. A transport, independent approval and ownership are mandatory.

The SQLite journal is dedicated to the portfolio. No existing executor or credential is opened.
All quantities are base units. Pending/ambiguous orders must resolve before a new delta.
"""

from collections import defaultdict
from decimal import Decimal as D, ROUND_DOWN
import hashlib
import json
import sqlite3


def positive(v):
    d = D(str(v))
    if not d.is_finite() or d <= 0:
        raise ValueError("Unidade ou limite inválido.")
    return d


def aggregate(virtual, mode):
    if mode not in ("one-way", "hedge"):
        raise ValueError("Modo de posição desconhecido.")
    targets = defaultdict(lambda: D(0))
    for key, value in virtual.items():
        qty = D(str(value))
        if not qty.is_finite():
            raise ValueError("Quantidade virtual não finita.")
        if mode == "one-way":
            targets["BOTH"] += qty
        else:
            targets["LONG" if qty >= 0 else "SHORT"] += qty
    return targets


def allocate(weights, qty, step, fee):
    """Largest remainder by member key. Never allocate a fraction of one lot."""
    step = positive(step)
    qty = positive(qty)
    if qty % step or not weights:
        raise ValueError("Fill sem atribuição exata.")
    values = {k: positive(v) for k, v in sorted(weights.items())}
    total = sum(values.values())
    if qty > total or any(v % step for v in values.values()):
        raise ValueError("Fill fora das reservas.")
    ideals = {k: qty * v / total for k, v in values.items()}
    lots = {k: (v / step).to_integral_value(rounding=ROUND_DOWN) * step for k, v in ideals.items()}
    remainder = int((qty - sum(lots.values())) / step)
    for k in sorted(lots, key=lambda k: (lots[k] - ideals[k], k))[:remainder]:
        lots[k] += step
    paid = D(0)
    items = [(k, v) for k, v in lots.items() if v]
    rows = {}
    for i, (key, size) in enumerate(items):
        cost = fee - paid if i == len(items) - 1 else fee * size / qty
        rows[key] = dict(qty=str(size), fee=str(cost))
        paid += cost
    return rows


def wire(payload):
    return json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":"), default=str)


def fingerprint(obj):
    return hashlib.sha256(wire(obj).encode()).hexdigest()


class Consolidator:
    def __init__(self, path, scope, transport, authorize):
        if set(scope) != {"account", "campaign", "revision", "policy", "environment"} or not all(
            scope.values()
        ):
            raise ValueError("Vínculo Live incompleto.")
        self.scope = json.loads(wire(scope))
        self.key = fingerprint(scope)
        self.venue = transport
        self.authorize = authorize
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("""CREATE TABLE IF NOT EXISTS alg_intents(
            id TEXT PRIMARY KEY, scope TEXT, symbol TEXT, leg TEXT,
            status TEXT, body TEXT, receipt TEXT, seq INTEGER)""")

    def reconcile(self, symbol, desired, previous, event, now, mode="running"):
        if mode not in ("running", "pause", "drain") or not event:
            raise ValueError("Comando de gestão inválido.")
        p = self.scope["policy"]
        if not callable(self.authorize) or fingerprint(self.scope) != self.key:
            raise ValueError("Autorização ausente ou política alterada.")
        current = self.venue.snapshot(symbol)
        snapshot_hash = fingerprint(current)
        if (
            current["account"] != self.scope["account"]
            or current["environment"] != self.scope["environment"]
            or current["symbol"] != symbol
            or current["owner"] != self.key
            or current["foreign"]
            or current["mode"] != p["mode"]
            or current["leverage"] != p["leverage"]
            or current["currency"] != "USDT"
            or current["multiplier"] != 1
            or not current["eligible"]
            or not current["protectable"]
            or not current["market"]
        ):
            raise ValueError("Destino, propriedade, proteção ou instrumento incompatível.")
        if (
            current["pending"]
            or self.db.execute(
                """SELECT 1 FROM alg_intents WHERE scope=? AND symbol=?
            AND status NOT IN ('filled','canceled','rejected','virtual')""",
                (self.key, symbol),
            ).fetchone()
        ):
            raise ValueError("Ordem pendente. Reconcilie pelo identificador antes de enviar.")
        before = aggregate(previous, p["mode"])
        after = aggregate(desired, p["mode"])
        actual = {k: D(str(q)) for k, q in current["positions"].items()}
        legs = sorted(set(before) | set(after) | set(actual))
        if any(actual.get(k, 0) != before[k] for k in legs):
            raise ValueError("Intervenção externa ou fill não reconciliado.")
        step = positive(current["step"])
        if any(D(str(q)) % step for q in (*desired.values(), *previous.values())):
            raise ValueError("Alocação virtual incompatível com o passo.")
        bid, ask = positive(current["bid"]), positive(current["ask"])
        if not 0 <= now - current["time"] <= p["maxAgeMs"] or ask < bid:
            raise ValueError("Livro vencido ou cruzado.")
        # A different virtual owner can add risk even with zero change in net exposure.
        gross = sum(abs(D(str(v))) for v in desired.values())
        increasing = any(
            abs(D(str(q))) > abs(D(str(previous.get(k, 0)))) or D(str(q)) * D(str(previous.get(k, 0))) < 0
            for k, q in desired.items()
        )
        if increasing and (mode != "running" or gross * ask > positive(p["maxGross"])):
            raise ValueError("Aumento virtual bloqueado.")
        candidates = []
        for leg in legs:
            old, target = before[leg], after[leg]
            if old == target:
                continue
            # A reversal must flat the owned leg and receive an authoritative snapshot first.
            qty = -old if old * target < 0 else target - old
            reduce = old * qty < 0
            candidates.append((not reduce, leg, qty))
        if not candidates:
            if desired != previous:
                if not self.authorize(self.key, dict(symbol=symbol, type="virtual", members=desired), now):
                    raise ValueError("Alocação virtual sem autorização.")
            result = dict(
                status="virtual",
                fills=[],
                gross=str(sum(abs(D(str(v))) for v in desired.values())),
                net=str(sum(after.values())),
                allocation=desired,
            )
            client = "virtual" + fingerprint([self.key, symbol, event])
            body = wire(dict(desired=desired, previous=previous))
            self.db.execute(
                "INSERT OR IGNORE INTO alg_intents VALUES(?,?,?,?,?,?,?,0)",
                (client, self.key, symbol, "virtual", "virtual", body, wire(result)),
            )
            if self.db.execute("SELECT body FROM alg_intents WHERE id=?", (client,)).fetchone()[0] != body:
                raise ValueError("Evento virtual divergente.")
            return result
        opening, leg, delta = min(candidates)
        notional = abs(delta) * ask
        if (
            abs(delta) % step
            or abs(delta) > positive(current["maxQty"])
            or opening
            and (
                abs(delta) < positive(current["minQty"]) or abs(delta) * bid < positive(current["minValue"])
            )
        ):
            raise ValueError("Lote ou nominal incompatível.")
        if opening and (
            mode != "running"
            or (ask - bid) * 20000 / (bid + ask) > positive(p["maxSpreadBps"])
            or gross * ask > positive(p["maxGross"])
            or notional / positive(p["leverage"]) + notional * positive(p["feeReserve"])
            > positive(current["free"])
        ):
            raise ValueError("Aumento de exposição bloqueado.")
        direction = 1 if delta > 0 else -1
        weights = {}
        for k in sorted(set(desired) | set(previous)):
            left, right = D(str(previous.get(k, 0))), D(str(desired.get(k, 0)))
            if leg != "BOTH":
                left = aggregate({k: left}, p["mode"])[leg]
                right = aggregate({k: right}, p["mode"])[leg]
            change = (right - left) * direction
            if change > 0:
                weights[k] = str(change)
        if sum(D(x) for x in weights.values()) < abs(delta):
            raise ValueError("Delta sem origem.")
        client = "alg" + fingerprint([self.key, symbol, event, leg])[:27]
        order = dict(
            symbol=symbol,
            positionSide=leg,
            side="BUY" if delta > 0 else "SELL",
            quantity=str(abs(delta)),
            reduceOnly=not opening,
            clientOrderId=client,
            type="MARKET",
            expiresAt=current["time"] + p["maxAgeMs"],
        )
        body = dict(order=order, weights=weights, step=str(step), virtual=desired, previous=previous)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute(
                """SELECT 1 FROM alg_intents WHERE scope=? AND symbol=? AND status
                    NOT IN ('filled','canceled','rejected','virtual')""",
                (self.key, symbol),
            ).fetchone():
                raise ValueError("Reconciliação em andamento.")
            old = self.db.execute("SELECT body FROM alg_intents WHERE id=?", (client,)).fetchone()
            if old:
                raise ValueError("Evento já registrado.")
            if not self.authorize(self.key, order, now):
                raise ValueError("Autorização independente ausente, divergente ou vencida.")
            self.db.execute(
                "INSERT INTO alg_intents VALUES(?,?,?,?,?,?,NULL,-1)",
                (client, self.key, symbol, leg, "unknown", wire(body)),
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        # Durable before transport. Reject a changed book rather than retrying the same signal.
        if snapshot_hash != fingerprint(self.venue.snapshot(symbol)) or not self.authorize(
            self.key, order, now
        ):
            raise ValueError("Mercado ou conta mudou. Reconciliação obrigatória.")
        return self.update(client, self.venue.submit(order))

    def cancel(self, client, now):
        row = self.db.execute(
            "SELECT body,status FROM alg_intents WHERE id=? AND scope=?", (client, self.key)
        ).fetchone()
        if not row or row[1] not in ("pending", "partial"):
            raise ValueError("Cancelamento sem propriedade confirmada.")
        order = json.loads(row[0])["order"]
        if not self.authorize(self.key, dict(order, type="cancel"), now):
            raise ValueError("Cancelamento sem autorização.")
        self.venue.cancel(client)
        return self.recover(client)

    def recover(self, client):
        return self.update(client, self.venue.lookup(client))

    def update(self, client, reply):
        row = self.db.execute(
            "SELECT body,status,receipt,seq FROM alg_intents WHERE id=? AND scope=?", (client, self.key)
        ).fetchone()
        if not row or not reply or reply["clientOrderId"] != client:
            raise ValueError("Confirmação ausente ou ambígua.")
        body, status, last, seq = row
        if type(reply["seq"]) is not int or reply["seq"] < 0 or not D(str(reply["fee"])).is_finite():
            raise ValueError("Sequência ou custo inválido.")
        if reply["seq"] <= seq or status in ("filled", "canceled", "rejected"):
            return json.loads(last)
        body = json.loads(body)
        state = reply["status"]
        filled = D(str(reply["filled"]))
        if (
            state not in ("partial", "filled", "canceled", "rejected", "pending")
            or not filled.is_finite()
            or filled < 0
            or last
            and filled < D(json.loads(last)["filled"])
            or filled > D(body["order"]["quantity"])
            or state == "filled"
            and filled != D(body["order"]["quantity"])
            or state in ("rejected", "pending")
            and filled
        ):
            raise ValueError("Resposta de execução inconsistente.")
        allocation = allocate(body["weights"], filled, body["step"], D(str(reply["fee"]))) if filled else {}
        if filled and not self.venue.reconcile_protections(self.key, body["order"], allocation, reply):
            state = "unprotected"
        result = dict(
            clientOrderId=client, status=state, filled=str(filled), allocation=allocation, seq=reply["seq"]
        )
        self.db.execute(
            "UPDATE alg_intents SET status=?,receipt=?,seq=? WHERE id=? AND seq<?",
            (state, wire(result), reply["seq"], client, reply["seq"]),
        )
        return result


def catalog_coverage(root, members):
    """Read public listings only. Never infer account eligibility from a pair."""
    from .catalog import catalog_status

    view = catalog_status(root, "mainnet")
    ready = view["status"] == "ready"
    result = {}
    for m in members:
        symbol = m["symbol"]
        listed = ready and symbol in view["pairs"]
        result[m["key"]] = dict(
            pair=view["pairs"][symbol] if listed else None,
            reason="Conta, margem e proteções não homologadas."
            if listed
            else view["excluded"].get(symbol, "Sem par validado.")
            if ready
            else "Catálogo ausente ou vencido.",
            authorized=False,
        )
    return dict(
        updatedAt=view["updatedAtMs"],
        status=view["status"],
        members=result,
        listed=sum(bool(r["pair"]) for r in result.values()),
        authorized=0,
    )


class BingXPortfolioTransport:
    """Injected by an independently authorized executor. No keys or mode changes here.

    The owner supplies snapshots and fill/fee reconciliation from its account ledger.
    A client without permission to write remains read-only.
    """

    def __init__(self, venue, symbol, snapshot, fills, protect):
        self.venue = venue
        self.symbol = symbol
        self.read = snapshot
        self.fills = fills
        self.reconcile_protections = protect

    def snapshot(self, symbol):
        if symbol != self.symbol:
            raise ValueError("Outro contrato.")
        return self.read(symbol)

    def submit(self, order):
        if order["symbol"] != self.symbol or order["type"] != "MARKET":
            raise ValueError("Destino divergente.")
        client = order["clientOrderId"]
        params = self.venue.order_params(
            self.symbol,
            order["side"].lower(),
            order["quantity"],
            None,
            client,
            order["reduceOnly"],
            allow_market_entry=not order["reduceOnly"],
        )
        if order["positionSide"] in ("LONG", "SHORT"):
            params["positionSide"] = order["positionSide"]
            params.pop("reduceOnly", None)
        ack = self.venue.call(
            "swap/v2/trade/order",
            params,
            method="POST",
            **({} if order["reduceOnly"] else {"entry_expires_at": order["expiresAt"]}),
        )
        info = ack.get("order", ack)
        if info.get("symbol") != self.symbol or info.get("clientOrderId") != client:
            raise ValueError("Recibo ambíguo.")
        return self.lookup(client)

    def lookup(self, client):
        order = self.venue.order(self.symbol, client)
        if not order or order["clientId"] != client or order["symbol"] != self.symbol:
            raise ValueError("Ordem sem confirmação.")
        fills = self.fills(order)
        if D(str(fills["quantity"])) != D(str(order["filledQty"])):
            raise ValueError("Fills ou custos pendentes.")
        return dict(
            clientOrderId=client,
            seq=fills["seq"],
            fee=fills["fee"],
            filled=fills["quantity"],
            status={"cancelled": "canceled", "open": "pending"}.get(order["status"], order["status"]),
        )

    def cancel(self, client):
        self.venue.cancel(self.symbol, client)
