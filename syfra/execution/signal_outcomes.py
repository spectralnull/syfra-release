"""Read the selected wallet/account's evidence for one original Monitor decision."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext

from diagnostics.messages import HYPOTHETICAL_ORDER_TYPES, PAPER_REASONS, public_reason
from execution.campaign_runtime import sequence_offset
from execution.quote_retries import DEPTH_EXPIRED, WAITING, WAITING_DEPTH
from execution.spread_audit import attach_spreads
from execution.store import external_db


NO_LIVE_RECORD = "Sem registro de execução para esta conta"
NO_FILL = "Sem fill de abertura registrado · motivo não informado"
SIGNALS_ONLY = "Modo signals_only registrado nesta barra · paper desativado"
ACK = {"entry dispatched", "entry reserved"}
ORDER_STATES = {"dispatching", "unknown", "open", "partial", "filled", "awaiting-fills", "cancelled", "rejected"}


def result(status, message, **fields):
    return {"status": status, "message": message, **{k: v for k, v in fields.items() if v is not None}}


def positive(value):
    if not isinstance(value, (int, float, str)) or len(str(value)) > 96:
        raise ValueError("Invalid quantity")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Invalid quantity") from None
    if not number.is_finite() or number <= 0 or abs(number.adjusted()) > 64:
        raise ValueError("Invalid quantity")
    return number


def timestamp(value):
    return value if type(value) is int and 0 < value <= 8_640_000_000_000_000 else None


def paper_fill_time(fill):
    at_ms = timestamp(fill.get("at_ms"))
    if at_ms is not None:
        return at_ms
    value = fill.get("time")
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is not None:
                elapsed = stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)
                return timestamp(elapsed // timedelta(milliseconds=1))
        except (ValueError, OSError, OverflowError):
            pass
    return timestamp(value)


def signals_only(record):
    # Only evidence attached to this decision or its wallet observation is historical.
    return record.get("paperEntries") is False or record.get("admission_state") == "signals_only"


def paper_order_outcome(db, order_id, campaign, symbol, strategy, side):
    row = db.execute("SELECT value FROM paper_orders WHERE order_id=?", (order_id,)).fetchone()
    order = json.loads(row[0]) if row else {}
    if (order.get("campaign_id"), order.get("symbol"), order.get("strategy_id"), order.get("side"),
            order.get("purpose")) != (campaign, symbol, strategy, side, "entry"):
        return result("unavailable", "Vínculo da ordem paper indisponível.", strategyId=strategy)
    mode, status = order.get("mode"), order.get("status")
    fields = dict(strategyId=strategy, symbol=symbol, at=timestamp(order.get("updated_ms")),
                  orderStatus=status, orderQuantity=order.get("quantity"), limitPrice=order.get("limit_price"),
                  orderType="Market" if mode == "market" else "Limit",
                  timeInForce={"market": None, "ioc": "IOC"}.get(mode, "GTC"))
    if status == "cancelled":
        return result("cancelled", PAPER_REASONS.get(order.get("reason"), "Ordem paper cancelada."), **fields)
    if status == "open":
        return result("pending", "Ordem aceita no Paper, aguardando execução.", **fields)
    return result("unavailable", "Aguardando confirmação do fill no ledger paper.", strategyId=strategy)


def reversal_outcome(db, campaign, symbol, bar, key, original, strategies, account):
    if original.get("wallet_id") != account:
        return [result("no_record", "O evento pertence a outra carteira Paper.")]
    row = db.execute("SELECT value FROM reversal_events WHERE id=?", (key,)).fetchone()
    trace = json.loads(row[0]) if row else {}
    if (trace.get("wallet_id") != account or trace.get("campaign_id") != campaign
            or trace.get("symbol") != symbol or trace.get("bar_end") != bar or trace.get("strategy_id") not in strategies
            or trace.get("side") != original["side"] or trace.get("event") != original.get("entry_receipt_id")
            or trace.get("position_policy") != original["position_policy"]):
        return [result("unavailable", "Não foi possível confirmar o vínculo da reversão Paper.")]
    legs = []
    for leg in ("close", "open"):
        proof = trace["legs"].get(leg)
        if proof:
            if proof.get("id") != key + ":" + leg:
                return [result("unavailable", "Recibo da perna divergente.")]
            legs.append(dict(leg=leg, receiptId=proof["id"], orderId=proof["order_id"], at=proof["executed_ms"],
                             quantity=proof["quantity"], price=proof["price"], fee=proof["fee_usdt"],
                             nominal=proof["nominal_usdt"], side=proof["side"]))
    reason = trace["reversal_reason"]
    status = ("pending" if not trace["terminal"] else "opened" if reason == "opened" and "open" in trace["legs"]
              else "observed" if reason in ("superseded", "same_side", "conflicting_signals","signal_exit") else "declined")
    info = dict(policy=trace["position_policy"], desired="flat" if trace.get("exit_only") else trace["side"], actual=trace["actual_side"],
                receivedAt=trace["received_ms"], decisionAt=trace["decision_ms"], reason=reason,
                residual=trace["residual_qty"], recovered=bool(trace.get("recovered")), legs=legs)
    label = "Saída por sinal" if trace.get("exit_mode")=="signal_exit" else "Stop and Reverse"
    return [result(status, f"Paper · {label} · simulação", strategyId=trace["strategy_id"],
                   symbol=symbol, reversal=info)]


def paper_outcomes(db, campaign, symbol, bar, key, original, strategies, side_id):
    side = original["side"]
    # Always match the selected side's receipt. The other side shares the same
    # entry receipt; using that alone for the fill would join the wrong record.
    observations = {}
    for (raw,) in db.execute("""
        SELECT value FROM observations
        WHERE CASE WHEN json_valid(value) THEN json_extract(value, '$.receipts.' || ? || '.id') END = ?
          AND json_extract(value,'$.campaign_id')=? AND json_extract(value,'$.symbol')=?
          AND json_extract(value,'$.bar_end')=? AND json_extract(value,'$.side')=?
        ORDER BY id
    """, (side, side_id, campaign, symbol, bar, side)):
        obs = json.loads(raw)
        recorded_key, recorded_entry = obs.get("entry_key"), obs.get("entry_receipt_id")
        # Older wallet observations may carry only the directional receipt.
        # In that case the strategy must also belong to this shared decision.
        if recorded_key is None and recorded_entry is None and obs.get("strategy_id") not in strategies:
            continue
        if recorded_key is not None and recorded_key != key:
            continue
        if recorded_entry is not None and recorded_entry != original.get("entry_receipt_id"):
            continue
        if obs["receipts"][side].get("outcome") == "PASS" and isinstance(obs.get("strategy_id"), str):
            observations[obs["strategy_id"]] = obs

    fills = {}
    for (raw,) in db.execute("""
        SELECT value FROM fills
        WHERE CASE WHEN json_valid(value) THEN json_extract(value,'$.receipt_id') END = ?
          AND json_extract(value,'$.action')='open' AND json_extract(value,'$.campaign_id')=?
          AND json_extract(value,'$.symbol')=? AND json_extract(value,'$.side')=?
        ORDER BY id
    """, (side_id, campaign, symbol, side)):
        fill = json.loads(raw)
        if isinstance(fill.get("strategy_id"), str):
            fills.setdefault(fill["strategy_id"], []).append(fill)

    outcomes = []
    # A wallet observation can predate enrollment in the live publisher. It
    # remains valid evidence for that strategy even if the variant list is empty.
    for strategy in sorted(set(strategies) | observations.keys()):
        obs = observations.get(strategy, {})
        records = fills.get(strategy, [])
        if records:
            # Each paper admission is atomic and records a single opening fill.
            if len(records) != 1:
                outcomes.append(result("unavailable", "Fills de abertura conflitantes para esta variante.",
                                       strategyId=strategy))
                continue
            fill = records[0]
            item = result("opened", "Paper abriu posição.", strategyId=strategy,
                          quantity=str(positive(fill.get("quantity"))), at=paper_fill_time(fill), symbol=symbol)
        elif isinstance(obs.get("paper_order_id"), str) and obs["paper_order_id"]:
            item = paper_order_outcome(db, obs["paper_order_id"], campaign, symbol, strategy, side)
        elif obs.get("paper_entry_reason") == "signals_only":
            item = result("signals_only", SIGNALS_ONLY, strategyId=strategy)
        elif obs and obs.get("paper_entry_reason"):
            code = obs["paper_entry_reason"]
            reason = PAPER_REASONS.get(code) or public_reason(code, None) if isinstance(code, str) else None
            item = result("declined", reason or "Recusa paper registrada · motivo não identificado.",
                          strategyId=strategy)
        elif signals_only(obs) or signals_only(original):
            item = result("signals_only", SIGNALS_ONLY, strategyId=strategy)
        elif obs:
            item = result("no_fill", NO_FILL, strategyId=strategy)
        else:
            item = result("no_record", "Sem registro de execução para esta carteira", strategyId=strategy)
        outcomes.append(item)
    if not outcomes and signals_only(original):
        return [result("signals_only", SIGNALS_ONLY)]
    return outcomes or [result("no_record", "Sem registro de execução para esta carteira")]


def published_sequence(src, campaign, symbol, bar, key, receipt, side, side_id):
    rows = src.execute("""
        SELECT seq FROM live_signal_events
        WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.entry_receipt_id') END = ?
          AND json_extract(payload,'$.campaign_id')=? AND json_extract(payload,'$.signal_symbol')=?
          AND json_extract(payload,'$.bar_end_ms')=? AND json_extract(payload,'$.entry_key')=?
          AND json_extract(payload,'$.side')=? AND json_extract(payload,'$.side_receipt_id')=?
        LIMIT 2
    """, (receipt, campaign, symbol, bar, key, side, side_id)).fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous publication")
    return rows[0][0] if rows else None


def entry_validity(db, order):
    if order["price"] is None:
        return None, False
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_entry_validity'").fetchone():
        row = db.execute("SELECT tif,chase FROM monitor_entry_validity WHERE client_id=?", (order["client_id"],)).fetchone()
        if row:
            return row[0], bool(row[1])
    return "IOC", None  # Pre-upgrade GTC records are identified by their plan.


def order_result(db, order, decision):
    strategy, symbol = order["strategy"], order["symbol"]
    qty = positive(order["qty"])
    status = order["status"]
    fields = dict(strategyId=strategy, symbol=symbol, orderQuantity=str(qty),
                  orderStatus=status if status in ORDER_STATES else None, at=timestamp(order["created"]),
                  orderType="Market" if order["price"] is None else "Limit", limitPrice=order["price"], timeInForce=entry_validity(db, order)[0])
    if order["venue_id"]:
        # A venue ID is local to the native contract and account. Do not
        # attribute a fill if two local orders claim that same exchange ID.
        params = (order["account"], symbol, order["venue_id"])
        matches = db.execute("SELECT count(*) FROM orders WHERE account=? AND symbol=? AND venue_id=?", params)
        if matches.fetchone()[0] != 1:
            return result("unavailable", "O vínculo do fill com a ordem é ambíguo.", **fields)
        total, last_fill = Decimal(0), None
        with localcontext() as ctx:
            ctx.prec = 256
            fills = db.execute("SELECT time,payload FROM fills WHERE account=? AND symbol=? AND order_id=?", params)
            for stamp, raw in fills:
                fill = json.loads(raw)
                if fill.get("side") != order["side"] or not timestamp(stamp):
                    return result("unavailable", "O fill é incompatível com a ordem de entrada.", **fields)
                total += positive(fill.get("qty"))
                last_fill = max(last_fill or 0, stamp)
        if total > qty:
            return result("unavailable", "A quantidade confirmada excede a ordem.", **fields)
        if total:
            fields.update(quantity=str(total), at=last_fill)
            if total < qty:
                return result("partial", "Abertura parcial confirmada por fill.", **fields)
            return result("opened", "Abertura confirmada por fill.", **fields)
    if status == "rejected":
        # A failed final admission check rejects the local reservation before dispatch.
        # An exchange-confirmed rejection is reconciled with its native order id.
        if not order["venue_id"]:
            reason = public_reason(decision["reason"], "A reserva de entrada foi recusada antes do envio.")
            return result("not_sent", reason, **fields)
        return result("declined", public_reason(decision["reason"], "Ordem de entrada rejeitada."), **fields)
    if status == "cancelled" and Decimal(order["filled"]) == 0:
        return result("cancelled", "Ordem cancelada sem fill de abertura registrado.", quantity="0", **fields)
    return result("pending", "Ordem de entrada registrada · aguardando confirmação de fill.", **fields)


def monitor_chase_result(db, orders, plan, root, decision):
    legs = {r[0] for r in db.execute("SELECT client_id FROM monitor_chase_legs WHERE root=?", (plan["root"],))}
    indexed = {order["client_id"]: order for order in orders}
    if (set(indexed) != legs or plan["leaf"] not in legs or any(
        (order["client_id"] != root["client_id"] and order["parent"] != root["client_id"])
        or any(order[k] != root[k] for k in ("account", "symbol", "bar", "side", "strategy", "signal_symbol", "due"))
        for order in orders
    )):
        return result("unavailable", "As ordens do Chase divergem do sinal original.")
    views = {key: order_result(db, order, decision) for key, order in indexed.items()}
    for view in views.values():
        if view["status"] == "unavailable":
            return view
    leaf = views[plan["leaf"]]
    fields = {**leaf, "timeInForce": "GTC", "chaseLegs": len(legs), "orderQuantity": root["qty"],
              "entryDeadlineMs": plan["expires"]}
    if entry_validity(db, root)[1] is False:
        fields.pop("chaseLegs")
    if plan["cancel_error"]:
        fields["chaseReason"] = "Cancelamento pendente. " + public_reason(plan["cancel_error"], "Aguardando a BingX.")
    elif plan["reason"]:
        fields["chaseReason"] = public_reason(plan["reason"], "Consulte o registro do executor.")
    if plan["late_fill_ms"]:
        fields["lateFillMs"] = plan["late_fill_ms"]
    # The position belongs to the original signal even if it fills on a replacement.
    with localcontext() as ctx:
        ctx.prec = 256
        fills = [v for v in views.values() if v["status"] in ("partial", "opened")]
        total = sum((positive(v["quantity"]) for v in fills), Decimal(0))
        if total > positive(root["qty"]):
            return result("unavailable", "A quantidade confirmada excede a entrada autorizada.")
    if fills:
        complete = total == positive(root["qty"])
        fields.update(quantity=str(total), at=max(v["at"] for v in fills),
                      status="opened" if complete else "partial",
                      message="Abertura confirmada por fill." if complete else "Abertura parcial confirmada por fill.")
    elif plan["state"] != "done" and leaf["status"] == "cancelled":
        fields.update(status="pending", message="Chase aguarda a conciliação da ordem.")
    return fields


def live_outcomes(db, seq, venue, account, campaign, symbol, bar, side, receipt):
    outcomes = _live_outcomes(db, seq, venue, account, campaign, symbol, bar, side, receipt)
    if venue == "bingx" and outcomes[0]["status"] != "no_record" and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entry_depth_checks'"
    ).fetchone():
        check = db.execute("""SELECT * FROM entry_depth_checks WHERE account=? AND seq=? AND receipt=?""",
                           (account, seq, receipt)).fetchone()
        if check:
            for item in outcomes:
                item["depthNote"] = (
                    f'Última leitura insuficiente · {check["available"]} de {check["requested"]} '
                    f'dentro do limite de {check["price_bound"]} USDT · leituras insuficientes {check["checks"]}'
                )
                item.setdefault("entryDeadlineMs", check["expires"])
    return outcomes


def _live_outcomes(db, seq, venue, account, campaign, symbol, bar, side, receipt):
    # The selected account can have changed its mode/campaign since the bar.
    # The historical binding is the original envelope + (account, seq).
    decision = db.execute("""
        SELECT d.* FROM decisions d JOIN accounts a ON a.id=d.account
        WHERE a.venue=? AND d.account=? AND d.seq=? AND d.receipt=? AND d.symbol=?
    """, (venue, account, seq, receipt, symbol)).fetchone()
    if decision is None:
        return [result("no_record", NO_LIVE_RECORD)]
    fields = dict(strategyId=decision["strategy"], at=timestamp(decision["time"]))
    simulated_type = HYPOTHETICAL_ORDER_TYPES.get(decision["reason"])
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_details'").fetchone():
        observed = db.execute("SELECT quantity FROM observation_details WHERE account=? AND seq=?",
                              (account, seq)).fetchone()
        if observed is not None:
            reason = decision["reason"]
            message = ("Entrada hipotética registrada." if simulated_type else
                       "Simulação · " + public_reason(reason, "Entrada hipotética recusada."))
            quantity = str(positive(observed[0])) if observed[0] is not None else None
            return [result("observed", message, orderType=simulated_type, orderQuantity=quantity, **fields)]
    if simulated_type:
        return [result("observed", "Entrada hipotética registrada.", orderType=simulated_type, **fields)]
    orders = db.execute("""
        SELECT * FROM orders WHERE account=? AND campaign=? AND receipt=? AND purpose='entry'
    """, (account, campaign, receipt)).fetchall()
    if orders:
        roots = [o for o in orders if o["parent"] is None]
        if len(roots) != 1:
            return [result("unavailable", "Vínculo ambíguo entre as ordens e o sinal.", **fields)]
        order = roots[0]
        if (order["signal_symbol"] != symbol or order["bar"] != bar
                or order["side"] != ("buy" if side == "long" else "sell")):
            return [result("unavailable", "A ordem de entrada diverge do recibo registrado.", **fields)]
        if decision["strategy"] and decision["strategy"] != order["strategy"]:
            return [result("unavailable", "A estratégia da ordem difere da decisão registrada.", **fields)]
        if venue == "bingx" and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_chase_plans'"
        ).fetchone():
            plan = db.execute("SELECT * FROM monitor_chase_plans WHERE root=?", (order["client_id"],)).fetchone()
            if plan:
                return [monitor_chase_result(db, orders, plan, order, decision)]
        if len(orders) > 1:
            return [result("unavailable", "Mais de uma ordem de entrada vinculada ao recibo.", **fields)]
        return [order_result(db, order, decision)]
    if decision["reason"] in ACK:
        return [result("pending", "Entrada registrada · ordem ainda não localizada.", **fields)]
    if decision["reason"] == WAITING_DEPTH:
        return [result("awaiting_depth", "Aguardando volume para a quantidade integral, sem reservar margem ou vaga.", **fields)]
    if decision["reason"] == DEPTH_EXPIRED:
        return [result("not_sent", "O prazo do sinal venceu durante a espera por liquidez.", **fields)]
    if decision["reason"] == WAITING:
        return [result("awaiting_quote", "Aguardando cotação atual da Bybit dentro do prazo do sinal.", **fields)]
    reason = public_reason(decision["reason"], "Entrada bloqueada na admissão local · motivo não identificado.")
    return [result("not_sent", reason, **fields)]


def execution_outcomes(root, live_dir, signal_db, campaign, symbol, bar_end, entry_key,
                       original, strategies, venue, account):
    """Project a single verified original; all connections remain read-only."""
    side = original.get("side")
    receipts = original.get("receipts")
    selected = receipts.get(side) if isinstance(receipts, dict) and side in ("long", "short") else None
    if not isinstance(selected, dict) or selected.get("outcome") != "PASS":
        return []
    side_id, receipt = selected.get("id"), original.get("entry_receipt_id")
    if not isinstance(side_id, str) or not side_id:
        return [result("unavailable", "Recibo da direção indisponível para correlação.")]
    try:
        if venue == "paper":
            if not isinstance(account, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", account):
                return [result("unavailable", "Selecione uma carteira paper.")]
            monitor = root / "monitor"
            path = monitor / "paper.sqlite3" if account == "default" else monitor / "wallets" / (account + ".sqlite3")
        else:
            if venue not in ("bybit", "bingx") or not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account):
                return [result("unavailable", "Selecione uma conta de execução.")]
            if not isinstance(receipt, str) or not receipt:
                return [result("unavailable", "Recibo de entrada indisponível para localizar a publicação.")]
            seq = published_sequence(signal_db, campaign, symbol, bar_end, entry_key, receipt, side, side_id)
            if seq is None:
                return [result("unpublished", "Sinal detectado · publicação não localizada")]
            path = live_dir / "execution.sqlite3"
        if venue == "paper" and not path.exists() and signals_only(original):
            return [result("signals_only", SIGNALS_ONLY, strategyId=strategy) for strategy in strategies] or [
                result("signals_only", SIGNALS_ONLY)
            ]
        if not path.is_file() or path.is_symlink():
            return [result("unavailable", "Ledger da carteira ou conta selecionada não localizado.")]
        with closing(external_db(path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if venue == "paper":
                if original.get("position_policy"):
                    return reversal_outcome(db, campaign, symbol, bar_end, entry_key, original, strategies, account)
                return paper_outcomes(db, campaign, symbol, bar_end, entry_key, original, strategies, side_id)
            seq += sequence_offset(root)
            outcomes = live_outcomes(db, seq, venue, account, campaign, symbol, bar_end, side, receipt)
            if venue == "bingx" and any(item["status"] != "no_record" for item in outcomes):
                evidence = {"receiptId": receipt, "symbol": symbol}
                attach_spreads(db, account, {"signal:" + str(seq): evidence})
                if "spreadBps" in evidence:
                    for item in outcomes:
                        item["spreadBps"] = evidence["spreadBps"]
            return outcomes
    except (sqlite3.Error, OSError, KeyError, ArithmeticError, TypeError, ValueError, AttributeError):
        return [result("unavailable", "Não foi possível verificar os registros de execução deste sinal.")]
