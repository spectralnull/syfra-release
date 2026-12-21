"""QuantInsight Bybit inputs for reconciled research and point-in-time paper decisions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import quote

import requests

from quantinsight.data.providers.normalized_rest import BybitNormalizedProvider
from quantinsight.derivatives.bybit_funding import FundingReceipt, INDICATIVE, REALIZED
from quantinsight.derivatives.bybit_strategy import project_bybit_strategy
from quantinsight.exchange_types import Exchange, ExchangeProduct
from quantinsight.market_data.bybit_universe import capture_bybit_universe, load_bybit_universe
from quantinsight.market_data.derivative_observations import from_ms
from quantinsight.structure_flow.common import book_for, canonical_hash
from quantinsight.trade_flow import FeatureConfig, FeatureJournal, SQLiteFlowStore, SeriesSpec

STEP = 900_000
TWO_HOURS = 8 * STEP
DAY = 96 * STEP
DEADLINE = 30_000
FIELDS = {"oi_change_pct": "oi_change_pct_2h", "cvd_normalized_delta": "cvd_normalized_delta_2h",
          "funding_rate": REALIZED}


def _now():
    return (time.time_ns() + 999_999) // 1_000_000


def _missing(symbol, end, perspective, reason):
    row = dict(symbol=symbol, end_ms=end, perspective=perspective, window_end_ms=end // TWO_HOURS * TWO_HOURS,
               reasons=[reason], **dict.fromkeys(FIELDS))
    return dict(row, receipt_id=canonical_hash(row))


def _receipt(native):
    window = native.evidence["2h"]
    cvd = window["cvd"]
    settled = native.evidence["funding"][REALIZED]
    samples = window["oi_observations"]
    proof = dict(window_start_ms=window["window_start_ms"], oi_eligible=window["oi_eligible"],
                 oi_samples=[dict(time_ms=s["event_time_ms"], base=s["quantity_base"],
                                  available_at_ms=s["available_at_ms"], revision=s["record_sha256"]) for s in samples],
                 cvd=None if cvd is None else dict(revision=cvd["feature_revision"],
                        complete_minutes=cvd["coverage"]["complete_minutes"], buy=cvd["coverage"]["buy"],
                        sell=cvd["coverage"]["sell"], available_at_ms=cvd["available_at_ms"]),
                 funding=None if settled is None else dict(revision=settled["evidence_id"],
                        settlement_ms=settled["observation"]["event_time_ms"], available_at_ms=settled["available_at_ms"]))
    return dict(symbol=native.symbol, end_ms=native.evaluation_end_ms, perspective=native.perspective,
                window_end_ms=native.evidence["2h"]["window_end_ms"], available_at_ms=native.available_at_ms,
                receipt_id=native.receipt_id, evidence=proof,
                reasons=sorted({x for key in FIELDS.values() for x in native.reasons[key]}),
                **{out: None if native.values[key] is None else str(native.values[key]) for out, key in FIELDS.items()})


@lru_cache(maxsize=1)
def _archive():
    # Use the replay/validation shipped with the installed QuantInsight checkout.
    import quantinsight
    path = Path(quantinsight.__file__).resolve().parents[2] / "scripts" / "bybit_algomaker_history.py"
    spec = importlib.util.spec_from_file_location("_zustmme_qi_bybit_history", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _metrics(symbol, start, end, *, schedule=False):
    """Publication times are local receipt times. Ticker forecasts never substitute for a settlement."""
    args = dict(exchange=Exchange.BYBIT, product=ExchangeProduct.PERPETUALS, symbol=symbol)
    with requests.Session() as session:
        api = BybitNormalizedProvider(session=session, timeout=8)
        points = api.get_open_interest_history(**args, interval="15m", start_time=from_ms(start),
                                               end_time=from_ms(end)).records
        published = _now()
        oi = [dict(p.to_canonical_dict(historical=True), available_at_ms=published) for p in points]
        points = api.get_funding_rate_history(**args, start_time=from_ms(start-DAY), end_time=from_ms(end)).records
        published = _now()
        funding = [FundingReceipt.from_point(p, available_at_ms=published) for p in points]
        if schedule:
            tickers = api.get_funding_rate(**args)
            published = _now()
            funding.extend(FundingReceipt.from_point(p, available_at_ms=published) for p in tickers)
    return oi, funding


@lru_cache(maxsize=4)
def _catalog(path, mtime_ns):
    return load_bybit_universe(path)


def _state_catalog(state):
    path = state / "catalog.json.gz"
    return _catalog(path, path.stat().st_mtime_ns)


def _freeze_day(path, snapshot, member, start):
    source = _archive()
    day = datetime.fromtimestamp(start / 1000, timezone.utc).date().isoformat()
    symbol = member.symbol
    if member.launch_time_ms >= start + DAY or start + DAY > _now():
        raise ValueError("trade_archive_day_not_completed_or_listed")
    name = quote(symbol, safe="")
    url = f"https://public.bybit.com/trading/{name}/{name}{day}.csv.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent, prefix=".capture-") as tmp:
        raw = Path(tmp) / "public.csv.gz"
        with requests.get(url, stream=True, timeout=(8, 30)) as resp:
            resp.raise_for_status()
            with raw.open("wb") as target:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    target.write(chunk)
        digest = source.sha256_file(raw)
        received = _now()
        book = book_for("bybit", symbol)
        minutes, count = source.read_daily_trades(raw, book, start, received)
        # Preserve QI's original publication semantics for the derived minute archive.
        from dataclasses import replace
        publication = _now()
        oi, rates = _metrics(symbol, start, start + DAY)
        material = dict(schema=source.VERSION, symbol=symbol, start_ms=start, source_url=url,
                        received_at_ms=received, analysis_at_ms=_now(), archive_sha256=digest, source_rows=count,
                        metrics=dict(oi=oi, funding=[r.to_dict() for r in rates]),
                        minutes=[replace(b, available_at_ms=publication).to_dict() for b in minutes],
                        universe_selection=dict(snapshot_id=snapshot.snapshot_id,
                            selected_at_ms=snapshot.available_at_ms, max_age_ms=DAY))
        output = Path(tmp) / "frozen.gz"
        source.write_frozen(output, material)
        os.replace(output, path)


@lru_cache(maxsize=32)
def _replay(days, versions, symbol, catalog_id, starts):
    source = _archive()
    captures = [source.load_day(p) for p in days]
    for d, start in zip(captures, starts, strict=True):
        recorded = d.get("universe_selection", {})
        if (d["symbol"] != symbol or d["start_ms"] != start or
                recorded.get("snapshot_id") != catalog_id):
            raise ValueError("trade_archive_listing_or_date_mismatch")
    latest = max(d["analysis_at_ms"] for d in captures)
    replay = source.DailyReplay.open(captures, analysis_at_ms=latest)
    return {r.evaluation_end_ms: _receipt(r) for r in replay.iter_receipts(15)}


_recent_errors = {}


def history(state, symbol, end_ms):
    """Lazy, exact 15m replay. Each complete UTC archive is reduced once and retained with its hash."""
    state = Path(state)
    if end_ms <= 0 or end_ms % STEP:
        raise ValueError("expected closed 15m UTC bar")
    day = (end_ms-1) // DAY * DAY
    days = (day-DAY, day) if end_ms-day < TWO_HOURS else (day,)
    key = (state, symbol, days)
    recent = _recent_errors.get(key)
    if recent and time.monotonic() < recent[0]:
        return _missing(symbol, end_ms, "reconciled", recent[1])
    try:
        snapshot = _state_catalog(state)
        member = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
        if end_ms - end_ms % TWO_HOURS - TWO_HOURS < member.launch_time_ms:
            return _missing(symbol, end_ms, "reconciled", "flow_window_before_listing")
        folder = state / "derivatives" / "history" / snapshot.snapshot_id / symbol
        paths = tuple(folder / f"{d}.json.gz" for d in days)
        with snapshot.activate(snapshot.available_at_ms, max_age_ms=DAY):
            for d, path in zip(days, paths):
                if not path.exists():
                    _freeze_day(path, snapshot, member, d)
            return _replay(paths, tuple(p.stat().st_mtime_ns for p in paths), symbol, snapshot.snapshot_id, days)[end_ms].copy()
    except (OSError, ValueError, KeyError, RuntimeError, requests.RequestException) as exc:
        reason = _error("research_derivatives", exc)
        _recent_errors[key] = (time.monotonic() + 120, reason)
        return _missing(symbol, end_ms, "reconciled", reason)


def _error(prefix, exc):
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f"{prefix}_http_{exc.response.status_code}"
    if isinstance(exc, requests.RequestException):
        return f"{prefix}_network_{type(exc).__name__}"
    return f"{prefix}_{type(exc).__name__}: {str(exc)[:160]}"


class LiveInputs:
    """Single caller drives a bounded worker pool; prepare and peek perform no I/O."""
    def __init__(self, state):
        self.state = Path(state)
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="qi-derivatives")
        self.jobs = {}
        self.cache = {}
        self.catalog = None
        self.catalog_job = None
        self.catalog_retry_ms = 0
        self.last_attempt = {}

    def _catalog_for_live(self):
        try:
            flow_path = self.state / "derivatives" / "live" / "catalog.json"
            recorded = load_bybit_universe(flow_path) if flow_path.is_file() else _state_catalog(self.state)
            if 0 <= _now()-recorded.observed_from_ms < DAY // 2:
                return recorded
        except (OSError, ValueError):
            pass
        return capture_bybit_universe()

    def _collect(self, catalog, symbol, aligned, previous):
        now = _now()
        root = self.state / "derivatives" / "live"
        path = root / (symbol + ".sqlite")
        metadata = json.loads((root / (symbol + ".json")).read_text(encoding="utf-8"))
        with catalog.activate(now, max_age_ms=DAY):
            member = catalog.contract_at(symbol, decision_at_ms=now, max_age_ms=DAY)
            book = book_for("bybit", symbol)
            if (metadata.get("symbol") != symbol or metadata.get("listing") !=
                    [symbol, member.base_asset, member.launch_time_ms, member.symbol_id]):
                raise ValueError("journal_listing_mismatch")
            if int(metadata["metadata_known_ms"]) > now:
                raise ValueError("journal_metadata_after_cutoff")
            if not path.is_file():
                raise FileNotFoundError("flow_journal_unavailable")
            old = (previous or {}).get("snapshot")
            if (old is not None and old.event_time_ms == aligned and old.eligible and
                    old.spec.segment == metadata["segment"] and old.known_at_ms == metadata["metadata_known_ms"]):
                snapshot = old
            else:
                spec = SeriesSpec(book.base_asset, "linear", books=(book,), unit="base", anchor_ms=0,
                                  segment=metadata["segment"])
                with SQLiteFlowStore.open_readonly(path) as source:
                    view = FeatureJournal(spec, FeatureConfig(windows=(120,240)), {book:source},
                                          known_at_ms=int(metadata["metadata_known_ms"]))
                    snapshot = next(s for s in view.at(aligned, decision_at_ms=now) if s.window_minutes == 120)
            oi, rates = _metrics(symbol, aligned-TWO_HOURS, now, schedule=True)
            tick = max((r for r in rates if r.feature == INDICATIVE), key=lambda r:r.event_time_ms, default=None)
            settled = max((r.event_time_ms for r in rates if r.feature == REALIZED), default=0)
            last_due = (previous or {}).get("next_funding_ms", 0)
            expected = max((previous or {}).get("expected_settlement",0), last_due if 0 < last_due <= now else 0)
            schedule = tick.observation["values"] if tick else {}
            next_funding = schedule.get("next_funding_ms") or 0
            if next_funding and schedule.get("interval_hours"):
                # Require the latest expected debit/credit, even on a cold monitor restart.
                scheduled = next_funding - int(Decimal(schedule["interval_hours"]) * 3_600_000)
                if scheduled <= now:
                    expected = max(expected,scheduled)
            oi_grid = {int(o["event_time_ms"]) for o in oi}
            oi_complete = all(t in oi_grid for t in range(aligned-TWO_HOURS, aligned+1, STEP))
            return dict(snapshot=snapshot, oi=oi, rates=rates, requested_at_ms=now, captured_at_ms=_now(),
                        next_funding_ms=next_funding, settled_ms=settled, expected_settlement=expected,
                        oi_complete=oi_complete, catalog=catalog, requested_end=aligned)

    @staticmethod
    def _covers(entry, bar_end):
        return (entry.get("requested_end") == bar_end // TWO_HOURS * TWO_HOURS and
                (entry["requested_at_ms"] >= bar_end or bar_end < entry["next_funding_ms"]) and
                entry["settled_ms"] >= entry["expected_settlement"])

    def prepare(self, symbols, bar_end):
        now = _now()
        symbols = tuple(dict.fromkeys(symbols))
        scope = set(symbols)
        for sym in self.cache.keys()-scope:
            self.cache.pop(sym, None)
            self.last_attempt.pop(sym, None)
        for sym, job in list(self.jobs.items()):
            if job.done():
                del self.jobs[sym]
                try:
                    result = job.result()
                except Exception as exc:
                    result = dict(self.cache.get(sym, {}), error=_error("paper_derivatives", exc))
                if sym in scope:
                    self.cache[sym] = result
        if self.catalog_job is not None and self.catalog_job.done():
            try:
                self.catalog = self.catalog_job.result()
            except Exception:
                self.catalog_retry_ms = now + 30_000
            self.catalog_job = None
        if not symbols:
            return
        if self.catalog is None or now-self.catalog.available_at_ms >= DAY // 2:
            if self.catalog_job is None and now >= self.catalog_retry_ms:
                self.catalog_job = self.pool.submit(self._catalog_for_live)
            if self.catalog is None or now-self.catalog.available_at_ms >= DAY:
                return
        aligned = bar_end // TWO_HOURS * TWO_HOURS
        for sym in symbols:
            if sym in self.jobs:
                continue
            previous = self.cache.get(sym, {})
            # After a completed HTF capture, any 15m interior bar can reuse it.
            # Poll every bar for the newest realized funding event; failure cannot mask a new settlement.
            if self._covers(previous,bar_end) and not previous.get("error"):
                # Reuse the reported realized rate until the actual next settlement. For a
                # partial window allow late minute and OI publications a bounded refresh.
                if previous["snapshot"].eligible and previous["oi_complete"]:
                    continue
                if self.last_attempt.get(sym,0) > now - 300_000:
                    continue
            if self.last_attempt.get(sym,0) > now - (120_000 if previous.get("error") else 10_000):
                continue
            self.last_attempt[sym] = now
            self.jobs[sym] = self.pool.submit(self._collect, self.catalog, sym, aligned, previous)

    def peek(self, symbol, bar_end, now):
        entry = self.cache.get(symbol, {})
        if now < bar_end or now-bar_end > DEADLINE:
            return _missing(symbol, bar_end, "as_known", "decision_deadline_exceeded")
        if entry.get("error"):
            return _missing(symbol, bar_end, "as_known", entry["error"])
        if not self._covers(entry,bar_end) or entry["captured_at_ms"] > now:
            return _missing(symbol, bar_end, "as_known", "flow_funding_capture_pending")
        try:
            with entry["catalog"].activate(now, max_age_ms=DAY):
                result = project_bybit_strategy(symbol=symbol, evaluation_end_ms=bar_end,
                        decision_at_ms=now, observations=entry["oi"], funding=entry["rates"],
                        cvd={120:entry["snapshot"]}, max_decision_delay_ms=DEADLINE)
                return _receipt(result)
        except (ValueError, RuntimeError, KeyError) as exc:
            return _missing(symbol, bar_end, "as_known", _error("paper_derivatives", exc))

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
