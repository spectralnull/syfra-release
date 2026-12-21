"""Read-only public Bybit prices and QuantInsight sweeps of confirmed price pivots."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
import math
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import requests

from signal_outbox import SWEEP_BRACKET
from research_profile import V6_PRESET

STEP = 900_000  # default interval for pre-existing 15m campaigns
BAR_TABLES = {15: "observed_bars", 120: "observed_bars_2h"}
DAY = 86_400_000
KLINE_LIMIT_MESSAGE = "Bybit kline: Too many visits. Exceeded the API Rate Limit."


def milliseconds():
    return time.time_ns() // 1_000_000


class KlineRateLimit(ValueError):
    def __init__(self, headers):
        super().__init__(KLINE_LIMIT_MESSAGE)
        now = milliseconds() / 1000
        delays = [1.0]
        retry = headers.get("Retry-After", "")
        try:
            delays.append(float(retry))
        except ValueError:
            try:
                delays.append(parsedate_to_datetime(retry).timestamp() - now)
            except (ValueError, TypeError, OverflowError):
                pass
        try:
            delays.append(int(headers.get("X-Bapi-Limit-Reset-Timestamp", "")) / 1000 - now)
        except (ValueError, OverflowError):
            pass
        self.delay = max(d for d in delays if math.isfinite(d))


def public(path, *, session=None, **query):
    address = "https://api.bybit.com/v5/market/" + path + "?" + urlencode({"category": "linear", **query})
    headers = {"User-Agent": "zustmme-paper/1.0", "Accept": "application/json"}
    start = milliseconds()
    if session is not None:
        with session.get(address, headers=headers, timeout=12, allow_redirects=False) as response:
            if response.status_code == 429 and path == "kline":
                raise KlineRateLimit(response.headers)
            if response.is_redirect:
                raise ValueError("unexpected redirect on public Bybit market request")
            response.raise_for_status()
            body = response.json()
            headers = response.headers
    else:
        request = Request(address, headers=headers)
        try:
            with urlopen(request, timeout=12) as response:
                body = json.load(response)
                headers = response.headers
        except HTTPError as error:
            if path == "kline" and error.code == 429:
                error.close()
                raise KlineRateLimit(error.headers or {}) from error
            raise
    end = milliseconds()
    if path == "kline" and str(body["retCode"]) in ("10006", "429"):
        raise KlineRateLimit(headers)
    if str(body["retCode"]) != "0":
        raise ValueError(f"Bybit {path}: {body.get('retMsg')}")
    if not start - 60_000 <= int(body["time"]) <= end + 2000:
        raise ValueError("Bybit response outside local reception window")
    result = body["result"]
    if result.get("category", "linear") != "linear":
        raise ValueError("incorrect Bybit market")
    return result, start, end, int(body["time"])


def quote(symbol):
    result, _, observed, event = public("tickers", symbol=symbol)
    row, = result["list"]
    if row["symbol"] != symbol:
        raise ValueError("ticker symbol mismatch")
    last, mark = Decimal(row["lastPrice"]), Decimal(row["markPrice"])
    if min(last, mark) <= 0:
        raise ValueError("invalid quote")
    return {"last": str(last), "mark": str(mark), "bid": row.get("bid1Price"), "ask": row.get("ask1Price"), "at": observed, "event": event,
            "bid_size": row.get("bid1Size"), "ask_size": row.get("ask1Size"), "next_funding": int(row["nextFundingTime"])}


def funding_record(symbol, due):
    result, _, _, _ = public("funding/history", symbol=symbol, startTime=due, endTime=due, limit=1)
    rows = [r for r in result["list"] if r["symbol"] == symbol and int(r["fundingRateTimestamp"]) == due]
    if len(rows) != 1:
        raise ValueError("funding settlement pending")
    result, _, _, _ = public("mark-price-kline", symbol=symbol, interval="1", start=due, end=due, limit=1)
    marks = [r for r in result["list"] if int(r[0]) == due]
    if result["symbol"] != symbol or len(marks) != 1 or Decimal(marks[0][1]) <= 0:
        raise ValueError("settlement MARK unavailable")
    return Decimal(rows[0]["fundingRate"]), Decimal(marks[0][1])


class CapturePending(Exception):
    """The collection job is still running within this candle's decision window."""


class CandleRequests:
    """Share exchange cooldowns between this Monitor's public LAST-candle threads."""

    def __init__(self, minutes=15):
        self.minutes = minutes
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.resume_at = 0.0
        self.issues = {}
        self.idle_sessions = []

    def close(self):
        with self.lock:
            self.closed.set()
            for session in self.idle_sessions:
                session.close()
            self.idle_sessions.clear()

    def request(self, symbol, end, count):
        # Give each in-flight request exclusive use of its HTTPS session. Closing
        # the feed releases idle sockets immediately and busy ones on return.
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError("candle collection stopped")
            if self.idle_sessions:
                session = self.idle_sessions.pop()
            else:
                session = requests.Session()
                # Public market data must never use implicit .netrc credentials.
                session.auth = lambda prepared: prepared
        try:
            return public("kline", session=session, symbol=symbol, interval=self.minutes, end=end - 1, limit=count)
        finally:
            with self.lock:
                if self.closed.is_set():
                    session.close()
                else:
                    self.idle_sessions.append(session)

    def issue(self, symbol, end):
        with self.lock:
            bar, reason = self.issues.get(symbol, (None, None))
            return reason if bar == end else None

    def fetch(self, symbol, end, count):
        for attempt in range(2):
            while not self.closed.is_set():
                with self.lock:
                    delay = self.resume_at - time.monotonic()
                    if delay <= 0:
                        break
                    if self.issues.get(symbol, (None,))[0] != end:
                        self.issues[symbol] = (end, "bybit_kline_deferred_by_rate_limit")
                self.closed.wait(min(delay, threading.TIMEOUT_MAX))
            if self.closed.is_set():
                raise RuntimeError("candle collection stopped")
            try:
                return self.request(symbol, end, count)
            except KlineRateLimit as error:
                with self.lock:
                    self.resume_at = max(self.resume_at, time.monotonic() + error.delay)
                    self.issues[symbol] = (end, "bybit_kline_request_failed")
                if attempt:
                    raise


class Feed:
    def __init__(self, db, sweep_minutes=15):
        self.db = db
        self.catalog = None
        self._sma = None
        self._mss = None
        self._occ = None
        self._native = None
        self._open_interval(sweep_minutes)

    def _open_interval(self, minutes):
        # Retain the existing 15m ledger. A 2h candle can have the same open
        # timestamp as a 15m candle, so it uses a separate table and journal.
        self.bar_table = BAR_TABLES[minutes]
        self.minutes = minutes
        self.step = minutes * 60_000
        self.pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix='zustmme-feed')
        self.candles = CandleRequests(minutes)
        self.requests = {}
        self.capture_errors = {}
        self.models = {}
        self.db.execute(f"CREATE TABLE IF NOT EXISTS {self.bar_table}(symbol TEXT, opened INTEGER, payload TEXT, received INTEGER, PRIMARY KEY(symbol, opened))")

    def update_catalog(self):
        from quantinsight.market_data.bybit_universe import capture_bybit_universe
        if self.catalog is None or milliseconds() - self.catalog.available_at_ms > DAY // 2:
            self.catalog = capture_bybit_universe()
        return self.catalog

    def prepare(self, symbols, *, sweep_minutes=None):
        if sweep_minutes is not None and sweep_minutes != self.minutes:
            self._close_interval()
            self._open_interval(sweep_minutes)
        for symbol in dict.fromkeys(symbols):
            now = milliseconds()
            end = now // self.step * self.step
            job = self.requests.get(symbol)
            if job is not None:
                requested_end, future = job
                if not future.done():
                    continue
                del self.requests[symbol]
                try:
                    self.store_capture(symbol, future.result(), requested_end)
                    self.capture_errors.pop(symbol, None)
                except Exception as error:
                    self.capture_errors[symbol] = (requested_end, now, str(error)[:180])
            failure = self.capture_errors.get(symbol)
            if failure and failure[0] == end and now - failure[1] < 1000:
                continue
            last, = self.db.execute(f"SELECT MAX(opened) FROM {self.bar_table} WHERE symbol=?", (symbol,)).fetchone()
            if last is not None and last >= end - self.step:
                continue
            count = 384 if last is None else max(2, min(384, (end - last) // self.step))
            self.requests[symbol] = (end, self.pool.submit(self.candles.fetch, symbol, end, count))

    def store_capture(self, symbol, response, end):
        result, start, received, generated = response
        if result["symbol"] != symbol:
            raise ValueError("unexpected kline symbol")
        rows = sorted((int(x[0]), x) for x in result["list"] if int(x[0]) + self.step <= min(start, generated, end))
        if not rows:
            raise ValueError("no closed bar")
        if any(opened % self.step for opened, _ in rows) or any(
                later[0] - earlier[0] != self.step for earlier, later in zip(rows, rows[1:])):
            raise ValueError("unaligned or incomplete Bybit candle history")
        with self.db:
            self.db.executemany(f"INSERT OR IGNORE INTO {self.bar_table} VALUES(?,?,?,?)",
                                [(symbol, opened, json.dumps(row), received) for opened, row in rows])

    def capture(self, symbol):
        self.prepare([symbol])
        return symbol not in self.requests

    @property
    def collecting(self):
        return bool(self.requests or (self._sma and self._sma.jobs) or (self._mss and self._mss.jobs) or (self._occ and self._occ.jobs) or (self._native and self._native.jobs))

    @property
    def sma_history(self):
        if self._sma is None:
            from sma_market import SmaHistory
            self._sma = SmaHistory(self.db)
        return self._sma

    @property
    def native_history(self):
        if self._native is None:
            from native_market import NativeHistory
            self._native = NativeHistory(self.db)
        return self._native

    @property
    def occ_history(self):
        if self._occ is None:
            from occ_market import OccHistory
            self._occ = OccHistory(self.db)
        return self._occ

    @property
    def mss_history(self):
        if self._mss is None:
            from mss_market import MssHistory
            self._mss = MssHistory(self.db)
        return self._mss

    def close(self):
        self._close_interval()
        if self._sma is not None:
            self._sma.close()
            self._sma = None
        if self._occ is not None:
            self._occ.close()
            self._occ = None
        if self._native is not None:
            self._native.close()
            self._native = None
        if self._mss is not None:
            self._mss.close()
            self._mss = None

    def _close_interval(self):
        self.candles.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        for model in self.models.values():
            model["journal"].close()

    def warmup(self, specs):
        # Hydrate existing journals away from the close; leave the account loop time to mark positions.
        if not specs:
            return
        spec_window = max(spec.get("entry_window_seconds", 30) for spec in specs.values()) * 1000
        stop = time.monotonic() + 1
        for symbol, spec in specs.items():
            phase = milliseconds() % self.step
            # A long-lived receipt does not preclude hydrating the next bar once capture completes.
            if (self.requests and phase <= spec_window) or phase >= self.step - 10_000 or time.monotonic() >= stop:
                break
            latest, = self.db.execute(f"SELECT MAX(opened) FROM {self.bar_table} WHERE symbol=?", (symbol,)).fetchone()
            model = self.models.get(symbol)
            if latest is not None and (not model or model["opened"] < latest):
                self.advance_model(spec, latest, limit=64)

    def advance_model(self, spec, latest, limit=-1):
        from quantinsight.structure_flow import MSSConfig, SweepConfig, book_for
        from quantinsight.structure_flow.common import Candle, canonical_hash
        from quantinsight.structure_flow.journal import StructureJournal
        from quantinsight.structure_flow.zones import PivotClusterSource
        symbol = spec["symbol"]
        catalog = self.update_catalog()
        member = catalog.contract_at(symbol, decision_at_ms=milliseconds(), max_age_ms=DAY)
        if any(Decimal(str(spec[k])) != getattr(member, a) for k,a in
               (("tick_size","tick_size"),("quantity_step","quantity_step"),("minimum_quantity","minimum_quantity"),
                ("minimum_notional_usdt","minimum_notional"))):
            raise ValueError("research instrument rules differ from active listing")
        with catalog.activate(milliseconds(), max_age_ms=DAY):
            book = book_for("bybit", symbol)
            model = self.models.get(symbol)
            # Rotate the bounded QuantInsight segment with the recorded observable warmup.
            observe = spec.get("preset") == V6_PRESET and spec.get("observe_v6b", False)
            if (model is None or model["count"] >= 8000 or ("memory" in model) != observe or
                    model["identity"] != (member.symbol_id, member.launch_time_ms)):
                if model:
                    model["journal"].close()
                start = max(latest - 383 * self.step, (member.launch_time_ms + self.step - 1) // self.step * self.step)
                model = self.models[symbol] = {
                    "identity": (member.symbol_id,member.launch_time_ms), "count": 0, "opened": start - self.step,
                    "journal": StructureJournal(":memory:", book, sweep_config=SweepConfig(member.tick_size),
                        mss_config=MSSConfig(member.tick_size), sweep_minutes=self.minutes, known_at_ms=0, segment=f"zustmme:{start}"),
                    "pivot": PivotClusterSource(book, self.minutes, "LAST", swing_length=20)}
                if observe:
                    from sweep_memory import Memory
                    model["memory"] = Memory(book, member.tick_size)
            tape = model["journal"]
            for opened, payload, received in self.db.execute(
                    f"SELECT opened,payload,received FROM {self.bar_table} WHERE symbol=? AND opened>? ORDER BY opened LIMIT ?",
                    (symbol, model["opened"], limit)):
                row = json.loads(payload)
                candle = Candle(book, self.minutes, "LAST", opened, opened + self.step, *map(Decimal, row[1:5]),
                                received, received, "bybit_v5_kline:" + canonical_hash(row))
                tape.publish(candle, published_at_ms=received)
                tape.publish(model["pivot"].push(candle), published_at_ms=received)
                if "memory" in model:
                    model["memory"].push(candle)
                model["candle"] = candle
                model["opened"] = opened
                model["volume"] = row[5]
                model["count"] += 1

            return model

    def technical_frame(self, symbol, opened, launched_at, at, last_row):
        import pandas as pd
        from strategy_rules import NATIVE_HISTORY_BARS, NativeHistoryUnavailable, SIDES, column

        start = opened - (NATIVE_HISTORY_BARS - 1) * self.step
        if start < launched_at:
            raise NativeHistoryUnavailable("native_indicator_history_unavailable")
        records = []
        for stamp, payload in self.db.execute(
            f"SELECT opened,payload FROM {self.bar_table} WHERE symbol=? AND opened>=? AND opened<? "
            "AND received<=? ORDER BY opened", (symbol, start, opened, at)
        ):
            row = json.loads(payload)
            records.append(dict(timestamp=stamp, **dict(zip(("open","high","low","close","volume"),
                                                            map(float, row[1:6])))))
        frame = pd.DataFrame(records + [last_row])
        for side in SIDES:
            col = column(side)
            frame[col] = 0.
            frame[col + "_valid"] = False
            frame.loc[frame.index[-1], [col, col + "_valid"]] = [last_row[col], last_row[col + "_valid"]]
        return frame

    def signals(self, spec):
        from research_profile import MSS_PRESET, SMA_PRESET
        if spec.get("preset") == MSS_PRESET:
            return self.mss_history.signal(spec, milliseconds(), milliseconds, self.update_catalog)
        if spec.get("preset") == SMA_PRESET:
            return self.sma_history.signal(spec, milliseconds(), milliseconds)
        import pandas as pd
        from mm_engine.strategy.ast import StrategyDef
        from mm_engine.strategy.evaluator import evaluate_strategy
        from quantinsight.structure_flow.common import canonical_hash
        from strategy_rules import RULE_CONFIG, column, evaluate_pair, register_entry_filters, required_source

        from strategy_rules import NativeHistoryUnavailable, native_confirmation

        symbol = spec["symbol"]
        source = required_source(symbol)
        if spec.get("sweep_minutes", 15) != self.minutes:
            raise ValueError("campaign candle interval differs from Monitor feed")
        self.capture(symbol)
        at = milliseconds()
        end = at // self.step * self.step
        row = self.db.execute(f"SELECT opened,received FROM {self.bar_table} WHERE symbol=? ORDER BY opened DESC LIMIT 1",
                              (symbol,)).fetchone()
        latest, received = row or (None, None)
        missing = latest != end - self.step
        window = spec.get("entry_window_seconds")
        deadline = end + (window * 1000 if window is not None else RULE_CONFIG["decision_delay_ms"])
        def unavailable(reason, missing):
            timing = {"bar_received_ms": None if missing else received, "evaluated_ms": at}
            reasons = [reason]
            if missing:
                failure = self.capture_errors.get(symbol)
                if failure and failure[0] == end:
                    timing["collection_error"] = failure[2]
                    reasons.append("bybit_kline_request_failed")
                else:
                    issue = self.candles.issue(symbol, end)
                    if issue:
                        reasons.append(issue)
                        if issue == "bybit_kline_request_failed":
                            timing["collection_error"] = KLINE_LIMIT_MESSAGE
            receipts = {side: {"id": canonical_hash((spec["campaign_id"],symbol,end,at,side,reasons,timing)),
                               "outcome":"UNAVAILABLE", "reasons":reasons, "available_at":at,
                               "valid_until":at,"evidence_ids":[],
                               "features":{"zone_source":"unavailable","required_zone_source":source,"source_reason":reason, **timing}}
                        for side in ("long","short")}
            return {"bar_end":end,"sweep_minutes":self.minutes,"side":None,"receipts":receipts}

        if missing or received > deadline or (window is not None and at > deadline):
            if at < deadline:
                raise CapturePending(symbol)
            reason = "last_candle_unavailable_by_deadline" if missing else "last_candle_received_after_deadline"
            if not missing and received <= deadline:
                reason = "decision_deadline_missed"
            return unavailable(reason, missing)
        model = self.advance_model(spec, latest)
        with self.catalog.activate(milliseconds(), max_age_ms=DAY):
            tape = model["journal"]
            candle = model["candle"]
            at = milliseconds()
            if candle.end_ms != end:
                raise ValueError("latest closed candle unavailable")
            v6 = spec.get("preset") == V6_PRESET
            if v6:
                import sweep_v6
            sweep_key = spec.get("campaign_id"), candle.end_ms, window, v6
            if model.get("sweep_key") != sweep_key:
                model["sweep_receipts"] = evaluate_pair(tape, end_ms=candle.end_ms, decision_ms=at,
                                                        close=candle.close, perspective="as_known",
                                                        entry_window_seconds=window)
                if v6:
                    raw = (candle.open, candle.high, candle.low, candle.close)
                    sweep = tape.latest("sweep", end, tape.cutoff(at, perspective="as_known"))
                    model["sweep_receipts"] = sweep_v6.project(
                        model["sweep_receipts"], symbol=symbol, opened=candle.start_ms, ohlc=raw,
                        tick=sweep_v6.event_tick(symbol, candle.start_ms, spec.get("tick_size")),
                        events=sweep.events if sweep else (), memory=model.get("memory"))
                model["sweep_key"] = sweep_key
            receipts = model["sweep_receipts"]
            frame = dict(timestamp=candle.start_ms, **{k: float(getattr(candle, k)) for k in ("open","high","low","close")},
                         volume=float(model["volume"]))
            for side, receipt in receipts.items():
                col = sweep_v6.column(side) if v6 else column(side, self.minutes)
                frame[col] = float(receipt.outcome == "PASS") if receipt.outcome != "UNAVAILABLE" else float("nan")
                frame[col + "_valid"] = receipt.outcome != "UNAVAILABLE"
            records = {s: {"id": r.decision_id, "outcome": r.outcome, "reasons": list(r.reasons),
                           "valid_until": r.valid_until_ms, "available_at": r.available_at_ms,
                           "evidence_ids": list(r.evidence_ids), "features": {**r.features, "bar_received_ms": received,
                           "evaluated_ms": r.available_at_ms}} for s, r in receipts.items()}
            passing = [s for s in receipts if receipts[s].outcome == "PASS"]
            sides = []
            if passing:
                strategy = StrategyDef.model_validate(spec["strategy_def"])
                if spec.get("technical_rule"):
                    try:
                        history = self.technical_frame(symbol, latest, model["identity"][1], at, frame)
                        flags = dict(zip(("long", "short"), native_confirmation(strategy, history)))
                    except NativeHistoryUnavailable:
                        flags = {}
                    at = milliseconds()
                    for side in passing:
                        record = records[side]
                        record["features"].update(technical_rule=spec["technical_rule"], sweep_receipt_id=record["id"],
                                                  evaluated_ms=at)
                        if side not in flags:
                            record.update(outcome="UNAVAILABLE", reasons=["native_indicator_history_unavailable"])
                        elif not flags[side]:
                            record.update(outcome="FAIL", reasons=["native_indicator_condition_failed"])
                        record["available_at"] = at
                        record["id"] = canonical_hash((spec["campaign_id"], spec["entry_key"], record["id"],
                                                       at, record["outcome"]))
                    sides = [side for side in passing if flags.get(side)]
                else:
                    if v6:
                        sweep_v6.register()
                    else:
                        register_entry_filters(self.minutes)
                    outputs = evaluate_strategy(strategy, pd.DataFrame([frame]))
                    sides = [s for s in passing if bool(outputs["entry_" + s].iloc[-1])]
            if len(sides) == 1 and spec.get("exit_mode") in (SWEEP_BRACKET, "sweep_wick_rr"):
                side = sides[0]
                record = records[side]
                wick = str(candle.low if side == "long" else candle.high)
                record["features"].update(exit_mode=spec["exit_mode"], sweep_stop_price=wick,
                                          sweep_receipt_id=record["id"])
                record["id"] = canonical_hash((record["id"], spec["exit_mode"], side, wick))
            if window is not None and milliseconds() > deadline:
                at = milliseconds()
                return unavailable("decision_deadline_missed", False)
            return {"bar_end": candle.end_ms, "sweep_minutes": self.minutes, "side": sides[0] if len(sides) == 1 else None,
                    "bybit_reference_price": str(candle.close), "listing_version": list(model["identity"]),
                    "receipts": records}
