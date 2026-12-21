"""Operator-confirmed live orders independent of Monitor campaigns."""

import json
import re
from uuid import UUID

from . import engine
from . import position_close
from .account_worker import current_feature
from .spread_audit import attach_spreads
from .store import ExecutionError, check_request, dispatch_lock, has_ticket_margin, matches_registration, money, transaction

TTL_MS = 60_000
PRICE_AGE_MS = 1_000
ACTIONS = {"manual-open", "manual-close", "manual-cancel"}


def worker_supports_tickets(db, at, *, margin=False, config=None):
    table = "manual_gtc_worker" if margin else "ticket_worker"
    return current_feature(db, config, table, at, max_age_ms=45_000)


def project_tickets(db, account, hidden_tickets):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_tickets'").fetchone():
        return []
    if has_ticket_margin(db):
        terms = """t.margin_usdt AS marginUsdt,t.leverage,
                   CASE WHEN t.price IS NOT NULL THEN t.time_in_force END AS timeInForce"""
    else:
        terms = "NULL AS marginUsdt,NULL AS leverage,CASE WHEN t.action='open' THEN 'IOC' END AS timeInForce"
    rows = [dict(r) for r in db.execute(
        f"""WITH hidden AS (SELECT value FROM json_each(?2)),
           recent AS (SELECT id FROM manual_tickets WHERE account=?1 AND id NOT IN (SELECT value FROM hidden)
                      ORDER BY created DESC,rowid DESC LIMIT 100)
           SELECT t.id,t.action,t.symbol,t.side,t.notional AS notionalUsdt,t.price AS limitPrice,{terms},
           t.quantity,t.parent AS entryId,t.created AS createdMs,
           CASE t.status WHEN 'chase_queued' THEN 'queued' ELSE t.status END AS status,t.reason,t.client_id AS clientId,
           o.status AS orderStatus,coalesce(o.filled,'0') AS filled,'manual:' || t.id AS receiptId
           FROM manual_tickets t LEFT JOIN orders o ON o.account=t.account AND o.client_id=t.client_id
           WHERE t.account=?1 AND t.id NOT IN (SELECT value FROM hidden) AND (t.id IN (SELECT id FROM recent) OR t.status IN ('queued','chase_queued','cancel_requested')
               OR o.status NOT IN ('filled','cancelled','rejected')) ORDER BY t.created DESC,t.rowid DESC""", (account, json.dumps(hidden_tickets)),
    )]
    if rows and db.execute("SELECT 1 FROM sqlite_master WHERE name='user_market_closes'").fetchone():
        audit = {r["ticket"]: r for r in db.execute("""SELECT u.ticket,u.entry,c.ref,u.origin,u.intervention
            FROM user_market_closes u JOIN position_close_targets c ON c.ticket=u.ticket
            WHERE u.account=? AND u.ticket IN (SELECT value FROM json_each(?))""",
            (account, json.dumps([t["id"] for t in rows])))}
        for ticket in rows:
            if ticket["id"] in audit:
                item = audit[ticket["id"]]
                ticket.update(intervention=item["intervention"], positionRef=item["ref"],
                              positionOrigin=item["origin"], entryId=item["entry"])
    attach_spreads(db, account, {"ticket:" + ticket["id"]: ticket for ticket in rows})
    from .manual_chase import attach_plans
    attach_plans(db, account, rows)
    return rows


def positive_amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,18})?", value):
        raise ExecutionError("Informe um valor decimal positivo.")
    return money(value, positive=True)


def validate(cmd):
    action = cmd["action"]
    fields = {"requestId", "expectedRevision", "action", "accountId"}
    market = action == "manual-open" and cmd.get("orderType") == "market"
    fields |= {"manual-open": {"symbol", "side"},
               "manual-close": {"quantity"}, "manual-cancel": {"ticketId"}}[action]
    if action == "manual-close":
        fields |= {"positionRef", "orderType"} if "positionRef" in cmd else {"entryId"}
        if "intervention" in cmd:
            if (cmd["intervention"] != "NET_DRAG" or cmd.get("orderType") != "market"
                    or "positionRef" not in cmd or cmd.get("side") not in ("long", "short")):
                raise ExecutionError("Intervenção de fechamento inválida.")
            fields |= {"intervention", "side"}
        if "positionRef" in cmd and cmd.get("orderType") == "limit":
            fields.add("limitPrice")
            if "timeInForce" in cmd:
                fields.add("timeInForce")
                if cmd["timeInForce"] not in ("IOC", "GTC", "FOK"):
                    raise ExecutionError("Validade de fechamento inválida.")
    if action == "manual-open":
        if market:
            fields |= {"orderType", "marginUsdt", "expectedLeverage"}
        else:
            fields.add("limitPrice")
            fields |= {"marginUsdt", "expectedLeverage", "timeInForce"} if "marginUsdt" in cmd else {"notionalUsdt"}
    if set(cmd) != fields or not isinstance(cmd["accountId"], str):
        raise ExecutionError("Campos inválidos para ordem manual.")
    if action == "manual-open":
        if (not isinstance(cmd["symbol"], str) or not re.fullmatch(r"[A-Z0-9]{1,32}-?USDT", cmd["symbol"])
                or cmd["side"] not in ("long", "short")):
            raise ExecutionError("Informe o contrato perpétuo USDT e o lado da entrada.")
        if "marginUsdt" in cmd:
            positive_amount(cmd["marginUsdt"])
            if positive_amount(cmd["expectedLeverage"]) < 1 or (not market and cmd["timeInForce"] not in ("GTC", "IOC", "FOK")):
                raise ExecutionError("Alavancagem ou validade da ordem manual inválida.")
        else:
            positive_amount(cmd["notionalUsdt"])
        if not market:
            positive_amount(cmd["limitPrice"])
    elif action == "manual-close":
        if "positionRef" in cmd:
            if (not isinstance(cmd["positionRef"], str) or not re.fullmatch(r"[a-f0-9]{64}", cmd["positionRef"])
                    or cmd["orderType"] not in ("market", "limit")):
                raise ExecutionError("Posição ou tipo de fechamento inválido.")
            if cmd["orderType"] == "limit":
                positive_amount(cmd["limitPrice"])
        elif not isinstance(cmd["entryId"], str) or not re.fullmatch(r"sf[a-f0-9]{32}", cmd["entryId"]):
            raise ExecutionError("Identificador da posição manual inválido.")
        positive_amount(cmd["quantity"])
    else:
        try:
            UUID(cmd["ticketId"])
        except (TypeError, ValueError, AttributeError):
            raise ExecutionError("Identificador do ticket inválido.") from None


def manual_position(db, ident, entry_id):
    pos = engine.attributed(db, ident).get(entry_id)
    if not pos or not pos["receipt"].startswith(("manual:", "test:")):
        raise ExecutionError("A posição manual não está aberta nesta conta.", 409)
    return pos


def enqueue(db, account, cmd, at, config):
    from .allocation import bucket_room

    margin = cmd.get("marginUsdt")
    selected_close = cmd["action"] == "manual-close" and "positionRef" in cmd
    extended = ((cmd["action"] == "manual-open" and cmd.get("orderType") == "market")
                or cmd.get("timeInForce") == "FOK" or (selected_close and "timeInForce" in cmd))
    if extended and (account["venue"] != "bingx" or not current_feature(
            db, config, "bingx_order_types_worker", at, max_age_ms=45_000)):
        raise ExecutionError("Este tipo ou validade exige o executor BingX atualizado.", 409)
    if not selected_close and (not worker_supports_tickets(db, at, margin=margin is not None, config=config) or account["reconciled"] is None
            or not 0 <= at - account["reconciled"] <= 120_000):
        raise ExecutionError("Aguarde a conciliação da conta pelo executor manual.", 409)
    snap = json.loads(account["snapshot"] or "{}")
    engine.verify_account(account, snap, write=True)
    if snap.get("positionFillHistoryPending"):
        raise ExecutionError("Aguarde a conciliação do histórico de fills antes de operar.", 409)
    if cmd["action"] == "manual-open":
        symbol, side = cmd["symbol"].replace("-", ""), cmd["side"]
        budget = positive_amount(margin if margin is not None else cmd["notionalUsdt"])
        if budget > min(bucket_room(db, account, snap, "manual"), money(snap["available"])):
            raise ExecutionError("O valor da ordem excede o saldo manual disponível.", 409)
        action, parent = "open", None
    elif selected_close:
        row, original = position_close.enqueue_target(db, account, cmd, at, config)
        native, side = row["symbol"], row["side"]
        action, symbol, parent = "close", native.replace("-", ""), None
    else:
        parent = cmd["entryId"]
        pos = manual_position(db, account["id"], parent)
        if positive_amount(cmd["quantity"]) > abs(pos["net"]):
            raise ExecutionError("Quantidade superior à posição manual confirmada.", 409)
        action, symbol, side = "close", pos["signal_symbol"], "long" if pos["net"] > 0 else "short"
    # The UI can lose the command response. A second confirmation for the same
    # contract while the first awaits reconciliation cannot stack queued entries.
    if db.execute(
        """SELECT 1 FROM manual_tickets t LEFT JOIN orders o ON o.client_id=t.client_id
           WHERE t.account=? AND t.symbol=? AND (t.status IN ('queued','chase_queued') OR
                 o.status NOT IN ('filled','cancelled','rejected'))""", (account["id"], symbol),
    ).fetchone():
        raise ExecutionError("O contrato já tem uma ordem manual pendente.", 409)
    db.execute(
        """INSERT INTO manual_tickets(id,account,uid,action,symbol,side,notional,price,quantity,parent,
           created,expires,status,margin_usdt,leverage,time_in_force) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'queued',?,?,?)""",
        (cmd["requestId"], account["id"], account["uid"], action, symbol, side,
         cmd.get("notionalUsdt"), cmd.get("limitPrice"), cmd.get("quantity"), parent, at, at + TTL_MS,
         margin, cmd.get("expectedLeverage"), cmd.get("timeInForce", "GTC" if selected_close and cmd["orderType"] == "limit" else "IOC")),
    )
    if selected_close:
        db.execute("INSERT INTO position_close_targets(ticket,symbol,ref) VALUES(?,?,?)",
                   (cmd["requestId"], native, cmd["positionRef"]))
        if "intervention" in cmd:
            db.execute("""INSERT INTO user_market_closes(ticket,account,uid,symbol,entry,origin)
                          VALUES(?,?,?,?,?,?)""",
                       (cmd["requestId"], account["id"], account["uid"], native, original, row["origin"]))


def request_cancel(db, account, ticket_id):
    from .manual_chase import stop_on_cancel
    stop_on_cancel(db, account["id"], ticket_id)
    row = db.execute(
        """SELECT t.status,t.client_id,o.status AS native FROM manual_tickets t LEFT JOIN orders o
           ON o.account=t.account AND o.client_id=t.client_id WHERE t.account=? AND t.uid=? AND t.id=?""",
        (account["id"], account["uid"], ticket_id),
    ).fetchone()
    if row is None:
        raise ExecutionError("Ticket não encontrado nesta conta.", 404)
    if row["native"] in ("filled", "awaiting-fills", "rejected") or row["status"] == "failed":
        raise ExecutionError("A ordem já terminou.", 409)
    if row["native"] == "cancelled" or row["status"] == "cancelled":
        return
    db.execute("UPDATE manual_tickets SET status=? WHERE id=?",
               ("cancel_requested" if row["client_id"] else "cancelled", ticket_id))


def ticket_command(db, configs, cmd, clock):
    validate(cmd)
    if not check_request(db, cmd):
        return
    ident = cmd["accountId"]
    with dispatch_lock(db, ident), transaction(db):
        digest = check_request(db, cmd)
        if not digest:
            return
        account = engine.account_for(db, ident)
        if not account or not account["uid"] or not matches_registration(account, configs.get(ident)):
            raise ExecutionError("Conecte a conta selecionada antes de operar.", 409)
        if cmd["action"] == "manual-cancel":
            request_cancel(db, account, cmd["ticketId"])
        else:
            enqueue(db, account, cmd, clock(), configs[ident])
        db.execute("INSERT INTO commands VALUES(?,?)", (cmd["requestId"], digest))
        db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")
