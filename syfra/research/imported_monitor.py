"""Adapter from accepted native setups to the selected Monitor Paper ledger."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from .account_runtime import base_root, readonly
from .alg_campaign import folder, get_revision
from .alg_contract import digest
from .alg_market import STEP, aggregate, collect, load
from .alg_monitor import apply, inputs
from .alg_runtime import link
from .imported_campaigns import accepted


def selected(gate):
    if not gate.file.is_file():
        return None
    with closing(readonly(gate.file)) as db:
        row = db.execute("""SELECT command,policy FROM commands
            WHERE json_extract(command,'$.action') IN ('period','research','reset')
            ORDER BY revision DESC LIMIT 1""").fetchone()
    if row:
        command = json.loads(row[0])
        if command.get("importedCampaign") and command["action"] == "period":
            return dict(command["importedCampaign"], startedAt=json.loads(row[1])["resumeAfterMs"])
    return None


class Stream:
    """Decode only closed UTC candles. Rebuild indicator context from checked packets on restart."""

    def __init__(self, root, source, revision, run):
        from factory.alg_replay import compile_member

        base = base_root(root)
        self.rev = get_revision(base, revision)
        receipt, members, self.terms = accepted(base, source)
        if receipt["revision"] != revision:
            raise ValueError("O recibo não pertence à revisão selecionada.")
        self.members = members
        self.models = {m["key"]: compile_member(m) for m in members}
        self.symbols = sorted({m["symbol"] for m in members})
        self.public = self.rev["policy"].get("paperFeed") == "bybit-public"
        self.path = root / "monitor/market" / run if self.public else base / "alg-market/closed"
        market = Path((folder(base) / "feeds" / revision).read_text())
        self.frames = {s: load(market, s, self.rev["market"]["files"][s])[0] for s in self.symbols}
        self.next_at = min(int(f.timestamp.iloc[-1]) + 2 * STEP for f in self.frames.values())
        self.pending = None

    def packet(self, now):
        at = self.next_at
        if at > now:
            return None
        if self.pending:
            if not self.pending.done():
                return None
            future, self.pending = self.pending, None
            future.result()
        path = self.path / f"{at}.json"
        if not path.is_file():
            if self.public:
                self.pending = _collector.submit(collect, self.path, self.symbols, self.terms, at, now)
            elif now - at > STEP:
                raise ValueError("Lote de mercado local ausente.")
            return None
        packet = json.loads(path.read_bytes())
        if packet["at"] != at or packet["market"] != "bybit_api/linear/LAST":
            raise ValueError("Lote de mercado ou fechamento UTC incorreto.")
        return packet

    def append(self, quotes, now):
        import pandas as pd
        for symbol, frame in self.frames.items():
            row = inputs(symbol, self.next_at, quotes[symbol], now)
            if row["timestamp"] > frame.timestamp.iloc[-1]:
                self.frames[symbol] = pd.concat([frame, pd.DataFrame([row])], ignore_index=True)

    def events(self, start, quotes):
        from factory.alg_replay import prefix, trades, prehistory, warmup_bars
        from monitor.alg_portfolio import events

        frames = {}
        for member in self.members:
            symbol, step, key = member["symbol"], member["step"], member["key"]
            if self.next_at % step:
                continue
            if (symbol, step) not in frames:
                frames[symbol, step] = aggregate(self.frames[symbol], step)
            candles = frames[symbol, step]
            model = self.models[key]
            bars = candles[candles.timestamp >= start]
            warm = prehistory(model, candles[candles.timestamp < start])
            if bars.empty or len(warm) + len(bars) <= warmup_bars(model):
                continue
            result = prefix(member, model, bars, warm)
            for event in events(member, dict(trades=trades(result))):
                if event["kind"] == "open" or event["reason"] in ("signal", "reverse", "reversal"):
                    event["at"] += step
                if event["at"] == self.next_at:
                    yield dict(event, decision=self.next_at, available=quotes[symbol]["available"])


# Market reads never keep the wallet selection lock or block control heartbeats.
_collector = ThreadPoolExecutor(max_workers=1, thread_name_prefix="paper-market")
stream_for = lru_cache(maxsize=4)(Stream)


def project(paper, db, state, book, campaign, at):
    """Persist occurrence identities, preserving multiple simultaneous fills on one symbol."""
    positions = state["positions"]
    for event in book.journal:
        key = event["key"]
        symbol = book.members[key]["symbol"]
        spec = dict(strategy_id=key, campaign_id=campaign)
        if event["kind"] == "open":
            signal = dict(**spec, symbol=symbol, time=paper.iso(at), bar_end=at, side=event["side"],
                          paper_entry_reason=event.get("rejected"), receipt_id=event["event"])
            db.execute("INSERT INTO observations(value) VALUES (?)", (json.dumps(signal),))
        if "filled" not in event:
            continue
        price, qty, fee = (Decimal(str(event[k])) for k in ("price", "filled", "fee"))
        if event["kind"] == "open":
            side = event["side"]
            positions[key] = dict(**spec, symbol=symbol, side=side, opened_at=paper.iso(at), opened_ms=at,
                                  entry_price=str(price), price=str(price), quantity=str(qty), entry_fee=str(fee),
                                  imported_event=event["event"], spec=spec)
            pnl = -fee
        else:
            position = positions.pop(key)
            if position["imported_event"] != event["event"]:
                raise ValueError("Saída de outro setup.")
            side = position["side"]
            trade = book.closed[key][-1]
            pnl = trade["gross"] - fee
            closed = dict(**spec, symbol=symbol, side=side, opened_at=position["opened_at"],
                          opened_ms=position["opened_ms"], closed_at=paper.iso(at),
                          entry_price=position["price"], exit_price=str(price), quantity=str(qty),
                          funding_usdt=str(-trade["funding"]), fees_usdt=str(trade["fee"]),
                          net_before_funding=str(trade["gross"] - trade["fee"]), exit_reason=event["reason"])
            db.execute("INSERT INTO trades VALUES (?,?,?)",
                       (symbol + "/" + key, position["opened_ms"], json.dumps(closed)))
        paper.log_fill(db, symbol, spec, side, event["kind"], qty, price, fee, pnl, at,
                       receipt_id=event["event"], reason=event.get("reason"))
    if set(positions) != set(book.positions):
        raise ValueError("Exposição divergente do livro Paper.")
    for key, leg in book.positions.items():
        positions[key].update(mark_price=str(leg["mark"]), mark_at_ms=at, funding_posted=str(-leg["funding"]),
                              margin_usdt=str(leg["margin"] + leg["reserve"]), leverage=book.policy["leverage"])
    state["cash"] = str(book.cash)
    state["imported"]["cursor"] = at
    paper.save(db, state)


def mode_for(policy, current, binding, wallet, at, state):
    if (not current or current["run"] != binding["run"] or wallet != binding["wallet"] or
            policy.get("paperWalletId") != wallet or not policy.get("paperEntries", True)):
        return "drain"
    if (policy["intent"] != "start" or policy.get("monitorPaused") or policy.get("monitorExecution") or
            at <= max(policy["resumeAfterMs"], policy.get("monitorResumeAfterMs", 0), state.get("selected_after_ms", 0))):
        return "pause"
    return "running"


def advance(paper, db, gate, wallet, state, book, campaign, at, events, quotes):
    binding = state["imported"]
    with gate.lock():
        mode = mode_for(gate.policy(), selected(gate), binding, wallet, at, state)
        db.execute("BEGIN IMMEDIATE")
        with db:
            old = db.execute("SELECT payload,hash FROM journal WHERE scope=? ORDER BY at DESC LIMIT 1",
                             (book.scope,)).fetchone() if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='journal'").fetchone() else None
            if old:
                record = json.loads(old[0])
                saved = record["state"]
                if (digest(record) != old[1] or saved["cursor"] != binding.get("cursor") or
                        Decimal(saved["cash"]) != Decimal(state["cash"]) or
                        set(saved["positions"]) != set(state["positions"])):
                    raise ValueError("Carteira e checkpoint divergentes.")
            elif binding.get("cursor") or state["positions"] or binding["capital"] != state["cash"]:
                raise ValueError("Checkpoint da carteira ausente.")
            if apply(db, book, at, paper.milliseconds(), events, quotes, mode):
                project(paper, db, state, book, campaign, at)


def tick(paper, db, gate, wallet, state, stream, binding, campaign):
    from monitor.alg_portfolio import Wallet

    allocation = dict(stream.rev["policy"], capital=binding["capital"])
    book = Wallet(stream.rev, stream.terms, wallet + "/" + binding["run"], allocation)
    start = (binding["startedAt"] // STEP + 1) * STEP
    db.execute("CREATE TABLE IF NOT EXISTS imported_packets(run TEXT, at INTEGER, hash TEXT, PRIMARY KEY(run,at))")
    while True:
        now = paper.milliseconds()
        at = stream.next_at
        if at <= binding.get("cursor", 0) and not (stream.path / f"{at}.json").is_file():
            raise ValueError("Lote já consumido ausente. Restaure a captura.")
        packet = stream.packet(now)
        if packet is None:
            break
        checksum = digest(packet)
        with db:
            db.execute("INSERT OR IGNORE INTO imported_packets VALUES(?,?,?)", (binding["run"], at, checksum))
            if db.execute("SELECT hash FROM imported_packets WHERE run=? AND at=?",
                          (binding["run"], at)).fetchone()[0] != checksum:
                raise ValueError("O lote mudou após a decisão.")
        quotes = packet["quotes"]
        stream.append(quotes, now)
        evaluate = at > max(start, binding.get("cursor", 0))
        if evaluate:
            events = list(stream.events(start, quotes))
            advance(paper, db, gate, wallet, state, book, campaign, at, events, quotes)
        stream.next_at += STEP
        if evaluate:
            break


def cycle(paper, db, root, gate, wallet_id, state):
    link()
    current = selected(gate)
    if not current or current["wallet"] != wallet_id:
        current = None
    binding = state.get("imported") if state["positions"] else None
    if not binding and not current:
        state.pop("imported", None)
        return None
    if not binding:
        prior = state.get("imported", {})
        binding = prior if prior.get("run") == current["run"] else dict(current, capital=state["cash"])
    campaign = "alg-" + binding["revision"]
    count, errors = 0, []
    try:
        if (state["positions"] and not state.get("imported")) or state.get("pending_entries") or state.get("funding"):
            raise ValueError("A carteira contém exposição ou pendências de outra campanha.")
        state["imported"] = binding
        stream = stream_for(root, binding["source"], binding["revision"], binding["run"])
        count = len(stream.members)
        tick(paper, db, gate, wallet_id, state, stream, binding, campaign)
    except Exception as exc:
        db.rollback()
        state = paper.ledger(db)
        errors.append(str(exc)[:220] or type(exc).__name__)
    policy = gate.policy()
    now = paper.milliseconds()
    mode = mode_for(policy, selected(gate), binding, wallet_id, now, state)
    portfolio = paper.portfolio_view(db, state, errors)
    if policy.get("monitorExecution"):
        errors.append("A execução da carteira exige os métodos definidos na revisão de origem.")
    ready = not errors and stream.next_at > now
    return dict(portfolio, status="degraded" if errors else "running" if ready else "warming",
                admission_state="blocked" if mode != "running" or errors else "accepting" if ready else "warming",
                rule_version="alg.portfolio@1", monitor_control_protocol=1, paper_execution_protocol=1,
                campaign_id=campaign, approved_count=count, applied_revision=policy["revision"],
                paperEntries=True, sweep_minutes=STEP // 60000, decision_delay_ms=0,
                admission_after_ms=max(policy["resumeAfterMs"], policy.get("monitorResumeAfterMs", 0)))
