"""Forward-only acquisition of the same native, fixed-origin 2h series as the SMA Factory."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from itertools import chain
import gzip
import hashlib
import json
import time

from market import CandleRequests, CapturePending
import sma_crossover as sma


@lru_cache(maxsize=8)
def factory_seed(path, expected_hash, symbol):
    """Use the exact historical observations which the Factory approved, including revisions."""
    try:
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != expected_hash:
                raise sma.CandleError("factory_sma_history_digest_mismatch")
            handle.seek(0)
            with gzip.open(handle, "rt", encoding="utf-8") as stream:
                pages = json.load(stream)
        rows = []
        received = 0
        for page in pages:
            data = page["response"]["result"]
            if data["symbol"] != symbol or data.get("category") != "linear":
                raise sma.CandleError("factory_sma_history_identity_mismatch")
            received = max(received, int(page["received_at_ms"]))
            rows.extend(data["list"])
        return sorted(rows, key=lambda row: int(row[0])), received
    except sma.CandleError:
        raise
    except (OSError, EOFError, KeyError, IndexError, ValueError, TypeError) as exc:
        raise sma.CandleError("factory_sma_history_unavailable") from exc


class ClosedHistory:
    def __init__(self, db):
        self.db = db
        self.archive_root = None
        db.execute(f"""CREATE TABLE IF NOT EXISTS {self.table}(
            symbol TEXT, opened INTEGER, payload TEXT, received INTEGER, PRIMARY KEY(symbol,opened))""")
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix=f"closed-{self.minutes}m-klines")
        self.candles = CandleRequests(self.minutes)
        self.jobs = {}
        self.cursors = {}
        self.failures = {}

    def close(self):
        self.candles.close()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def _store(self, symbol, first, end, result):
        page, started, received, server_at = result
        if page.get("symbol") != symbol or page.get("category", "linear") != "linear":
            raise ValueError("incorrect_closed_candle_market")
        rows = sorted(page["list"], key=lambda item: int(item[0]))
        self.validate_frame(rows, first, end, min(started, server_at))
        with self.db:
            self.db.executemany(f"INSERT OR IGNORE INTO {self.table} VALUES(?,?,?,?)",
                                ((symbol,int(row[0]),json.dumps(row),received) for row in rows))

    def ensure(self, symbol, anchor, end):
        """Poll existing work before enqueuing the first missing, contiguous page."""
        if end <= anchor:
            return True
        job = self.jobs.get(symbol)
        if job:
            first, until, future = job
            if not future.done():
                return False
            del self.jobs[symbol]
            try:
                self._store(symbol, first, until, future.result())
                self.failures.pop(symbol, None)
            except Exception as err:
                self.failures[symbol] = (first, time.monotonic(), getattr(err, "reason", "bybit_kline_request_failed"))
        # A position uses a moving anchor for catch-up; retain a single continuous
        # range per symbol, reuse it across campaigns only where it overlaps.
        left, cursor = self.cursors.get(symbol, (anchor, anchor))
        if not left <= anchor <= cursor:
            left = cursor = anchor
        if cursor < end:
            for opened, in self.db.execute(f"""SELECT opened FROM {self.table} WHERE symbol=?
                    AND opened>=? AND opened<? ORDER BY opened""", (symbol,cursor,end)):
                if opened != cursor:
                    break
                cursor += self.step_ms
        self.cursors[symbol] = (left,cursor)
        if cursor >= end:
            return True
        fail = self.failures.get(symbol)
        if not fail or fail[0] != cursor or time.monotonic() - fail[1] >= 10:
            count = min((end-cursor)//self.step_ms, 1000)
            until = cursor + count * self.step_ms
            self.jobs[symbol] = (cursor,until,self.pool.submit(self.candles.fetch,symbol,until,count))
        return False

    def rows(self, symbol, first, end, now):
        return [(json.loads(payload), observed) for payload,observed in self.db.execute(
            f"""SELECT payload,received FROM {self.table}
               WHERE symbol=? AND opened>=? AND opened<? AND received<=? ORDER BY opened""",
            (symbol,first,end,now))]


class SmaHistory(ClosedHistory):
    minutes = 120
    step_ms = sma.STEP_MS
    table = "observed_bars_2h"

    def validate_frame(self, rows, first, end, now):
        return sma.candle_frame(rows, expected_start_ms=first, expected_end_ms=end, now_ms=now)

    def signal(self, spec, now, clock):
        symbol, anchor = spec["symbol"], spec["history_start_ms"]
        end = now // sma.STEP_MS * sma.STEP_MS
        deadline = end + 1000 * spec["entry_window_seconds"]
        def identity(label):
            return hashlib.sha256(json.dumps([spec["campaign_id"],symbol,end,label]).encode()).hexdigest()

        def unavailable(reason):
            return dict(outcome="UNAVAILABLE", reasons=[reason], event_id=None, bar_end=end, features={},
                        available_at=clock())

        if not self.ensure(symbol,spec["history_end_ms"],end):
            if now <= deadline:
                raise CapturePending(symbol)
            long = unavailable(self.failures.get(symbol,(None,None,"sma_history_unavailable_by_deadline"))[2])
        elif now > deadline:
            long = unavailable("decision_deadline_missed")
        else:
            try:
                cut = spec["history_end_ms"]
                if end <= cut:
                    raise sma.CandleError("sma_bar_in_factory_period")
                path = (self.archive_root / spec["campaign_id"] / "public_data"
                        / f"{symbol}.sweep-120m.{anchor}-{cut}.json.gz")
                seed, received = factory_seed(path, spec["signal_klines_sha256"], symbol)
                if received > now:
                    raise sma.CandleError("factory_sma_history_not_yet_available")
                rows = self.rows(symbol,cut,end,now)
                frame = sma.candle_frame(chain(seed,(row for row,_ in rows)), now_ms=now,
                                         expected_start_ms=anchor, expected_end_ms=end)
                long = sma.evaluate(symbol,frame,end-sma.STEP_MS,nominal=spec.get("fixed_quote_usdt"))[end-sma.STEP_MS]
                long["available_at"] = clock()
                if long["available_at"] > deadline:
                    long = unavailable("decision_deadline_missed")
                else:
                    long["features"]["bar_received_ms"] = rows[-1][1]
            except sma.CandleError as err:
                long = unavailable(err.reason)
        event = long["event_id"]
        long.update(id=event or identity(long["reasons"]), valid_until=deadline+1, evidence_ids=[event] if event else [])
        long["features"].update(strategy_id=sma.STRATEGY_ID, strategy_version=sma.VERSION,
                                exit_mode=sma.EXIT_POLICY, evaluated_ms=long["available_at"])
        short = dict(id=identity("short_disabled"),outcome="DISABLED", reasons=["long_only_strategy"],
                     available_at=long["available_at"],valid_until=deadline+1,evidence_ids=[],features={})
        return dict(bar_end=end,timeframe="2h",sweep_minutes=120,side="long" if long["outcome"]=="PASS" else None,
                    bybit_reference_price=long["features"].get("reference_price"),receipts=dict(long=long,short=short))
