"""Venue-bound feeds, observed trading clocks and admission for the native Paper Monitor."""
import json
import sqlite3
from contextlib import nullcontext
from functools import partial, wraps
from hashlib import sha256

from .stock_worker import FIELD, VENUES, source_hash
from . import stock_bingx_worker as bx
from . import stock_mixed


def _observed(root, expected, at):
    """An open lot keeps its native identity. A refreshed schedule can still close it."""
    from .stock_catalog import load
    from .stock_universe import same_listing
    catalog = load(root, expected["exchange"], expected["environment"], at=at, asset=expected["assetClass"])[0]
    listing = catalog["listings"].get(expected["symbol"])
    if not same_listing(expected, listing):
        raise ValueError("stock_listing_or_units_changed")
    return catalog, listing


def _timer(position, listing, target, feed, at):
    """Recover the timer from observed source closes, never from elapsed wall time."""
    from market import STEP
    from quantinsight.market_data.stock_sessions import timed_exit

    timer = position.get("stockTimer")
    if not timer or position.get("exit_ms") is not None:
        return
    start, end = timer["fromMs"], at // STEP * STEP
    if end <= start:
        return
    feed.prepare([position["symbol"]])
    rows = [dict(openMs=opened, availableAtMs=received) for opened, received in feed.db.execute(
        "SELECT opened,received FROM observed_bars WHERE symbol=? AND opened>=? AND opened<? AND received<=? ORDER BY opened",
        (position["symbol"], start, end, at))]
    view = timed_exit(listing, target, rows, start, timer["bars"], [], as_of_ms=at, interval_ms=STEP)
    timer.update(observedBars=view["bars"], status=view["state"])
    if view["dueMs"] is not None:
        position["exit_ms"] = view["dueMs"]
        timer["dueMs"] = view["dueMs"]


def _unavailable(spec, end, at, reason):
    from quantinsight.structure_flow.common import canonical_hash
    receipts = {}
    for side in ("long", "short"):
        key = canonical_hash((spec["campaign_id"], spec["symbol"], end, side, reason))
        receipts[side] = dict(id=key, outcome="UNAVAILABLE", reasons=[reason], available_at=at,
                              valid_until=at, evidence_ids=[], features={"source_reason": reason})
    return dict(bar_end=end, side=None, sweep_minutes=15, receipts=receipts, stockRoute=spec["stockRoute"])


def _feed_class(root, base):
    """Keep the worker's journals, requests and throttling in a separate persistent cache."""
    import market
    from .stock_universe import compatible_revision

    class StockFeed(base):
        def __init__(self, revision):
            folder = root / "monitor" / "stock_perpetuals"
            folder.mkdir(parents=True, exist_ok=True)
            self.routes = {}
            self.observed = self.signal_catalog = None
            super().__init__(sqlite3.connect(folder / (sha256(revision.encode()).hexdigest() + ".sqlite3")))

        def listing(self, symbol, at):
            from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot
            catalog, listing = _observed(root, self.routes[symbol]["instrument"], at)
            if self.observed is None or self.observed.snapshot_id != catalog["revision"]:
                self.observed = PerpetualSnapshot.from_dict(catalog)
            if listing["exchange"] == "bybit":
                self.catalog = self.observed
            return listing

        def signal_listing(self, spec, at):
            symbol = spec["symbol"]
            expected = spec["stockRoute"]["instrument"]
            listing = self.listing(symbol, at)
            if expected["exchange"] == "bingx" and compatible_revision(expected, listing):
                if self.signal_catalog is None:
                    self.signal_catalog = bx.SignalCatalog(root, spec)
                self.signal_catalog.refresh(self.observed, listing, expected)
                self.catalog = self.signal_catalog
            return listing

        def bind(self, binding):
            self.routes[binding["instrument"]["symbol"]] = binding
            if binding["source"] == "bingx":
                self.candles.fetch = self.bingx_last

        def bingx_last(self, symbol, end, count):
            # Runs in the existing request pool, with no SQLite access.
            _, listing = _observed(root, self.routes[symbol]["instrument"], market.milliseconds())
            return bx.observed_last(listing, end, count)

        def update_catalog(self):
            # No invocation of the upstream crypto-only refresh.
            if not self.catalog:
                raise ValueError("stock_catalog_not_loaded")
            return self.catalog

        def store_capture(self, symbol, response, end):
            from quantinsight.market_data.stock_sessions import coverage
            result, start, received, generated = response
            listing = self.listing(symbol, received)
            rows = sorted((int(r[0]), r) for r in result["list"]
                          if int(r[0]) + self.step <= min(start, generated, end))
            if listing["exchange"] == "bingx":
                verified = result.get("exchange") == "bingx" and result.get("revision") == listing["revision"]
            else:
                verified = result.get("category") == "linear" and result.get("exchange", "bybit") == "bybit"
            if not rows or result["symbol"] != symbol or not verified:
                raise ValueError("stock_invalid_last_capture")
            view = coverage(listing, [t for t, _ in rows], rows[0][0], end, self.step, as_of_ms=received)
            if view["gapOpenMs"] or view["status"] == "unknown_session":
                raise ValueError("stock_unexpected_last_gap_or_unknown_session")
            valid = set(view["validOpenMs"])
            if len({t for t, _ in rows}) != len(rows):
                raise ValueError("stock_duplicate_last")
            with self.db:
                self.db.executemany("INSERT OR IGNORE INTO observed_bars VALUES(?,?,?,?)",
                                    ((symbol, t, json.dumps(r), received) for t, r in rows if t in valid))

        def advance_model(self, spec, latest, limit=-1):
            from quantinsight.market_data.stock_sessions import coverage
            symbol = spec["symbol"]
            at = market.milliseconds()
            listing = self.signal_listing(spec, at)
            if not compatible_revision(spec["stockRoute"]["instrument"], listing):
                return
            first = latest - 383*self.step
            observed = [dict(openMs=t, availableAtMs=received) for t, received in self.db.execute(
                "SELECT opened,received FROM observed_bars WHERE symbol=? AND opened BETWEEN ? AND ?",
                (symbol, first, latest))]
            view = coverage(listing, observed, first, latest+self.step, self.step, as_of_ms=at)
            if not view["segments"] or view["segments"][-1][-1] != latest:
                raise ValueError("stock_last_not_tradable")
            # Pivot producers require consecutive candles. Match the historical
            # reset without deleting older observations needed by open timers.
            segment = view["segments"][-1]
            start = latest
            for t in reversed(segment[:-1]):
                if t+self.step != start:
                    break
                start = t
            model = self.models.get(symbol)
            if model and model["opened"] < start:
                self.models.pop(symbol)["journal"].close()
            table = self.bar_table
            self.bar_table = (f"(SELECT * FROM observed_bars WHERE opened BETWEEN {start:d} AND {latest:d} "
                              f"AND received <= {at:d})")
            try:
                if listing["exchange"] == "bingx":
                    return bx.advance(self, spec, latest, limit, at)
                return super().advance_model(spec, latest, limit)
            finally:
                self.bar_table = table

        def signals(self, spec):
            from quantinsight.market_data.stock_sessions import session_at
            now = market.milliseconds()
            end = now // self.step * self.step
            route = spec["stockRoute"]
            listing = self.signal_listing(spec, now)
            if (route != self.routes[spec["symbol"]] or not compatible_revision(route["instrument"], listing)
                    or spec["stockWorker"] != source_hash()):
                return _unavailable(spec, end, now, "stock_listing_revision_changed")
            state = session_at(listing, end-1)["state"]
            if state != "open":
                return _unavailable(spec, end, now, "stock_session_" + state)
            bingx = route["source"] == "bingx"
            with bx.sweep_context(route["instrument"]) if bingx else nullcontext():
                result = super().signals(spec)
            if bingx:
                if "bybit_reference_price" in result:
                    result["reference_price"] = result.pop("bybit_reference_price")
                for receipt in result["receipts"].values():
                    receipt["reasons"] = [r.replace("bybit_kline_", "bingx_kline_")
                                          for r in receipt.get("reasons", ())]
            return dict(result, stockRoute=route, stockSession=session_at(listing, now))

        def close(self):
            try:
                super().close()
            finally:
                self.db.close()

    return StockFeed


def install(paper, root):
    if getattr(paper, "syfra_stocks", False):
        return
    from .stock_universe import route, validate
    stock_feed = _feed_class(root, paper.Feed)
    feeds = {}
    wallet = None

    def stream(binding):
        revision = binding["revision"]
        if revision not in feeds:
            feeds[revision] = stock_feed(revision)
        feed = feeds[revision]
        feed.bind(binding)
        return feed

    class MonitorFeed(paper.Feed):
        @property
        def collecting(self):
            return super().collecting or any(f.collecting for f in feeds.values())

        def close(self):
            for f in feeds.values():
                f.close()
            feeds.clear()
            super().close()

    cycle, admission = paper.cycle, paper.approval
    enter, open_position, update = paper.enter, paper.open_position, paper.update_position
    log_fill, ticket = paper.log_fill, paper.paper_orders.ticket
    audit, trace = paper.reversal.publish_audit, paper.reversal.trace
    history = paper.producers.history
    quote, manage_positions = paper.quote, paper.manage_positions
    advance = paper.reversal.advance
    shared_signal = paper.shared_signal

    @wraps(shared_signal)
    def shared(db, feed, spec, *args, **options):
        signal = shared_signal(db, feed, spec, *args, **options)
        binding = spec.get("stockRoute")
        # The installed shadow callback reads only the Bybit-specific field.
        # Supply the actual source close to the same policy on its exact horizon.
        if (binding and binding["source"] == "bingx" and binding["mode"] == "paper"
                and options.get("paper_entries") and binding["accountId"] == wallet
                and signal.get("stockRoute") == binding and signal.get("reference_price")):
            health = paper.health_module()
            if health and health.exists(db):
                health.mark_shadow(db, (health.paper_scope(wallet), spec["campaign_id"]), spec["symbol"],
                                   signal["bar_end"], signal["reference_price"])
        return signal

    def book(binding, symbol):
        from .stock_bingx import quote as bingx_quote
        if binding["instrument"]["symbol"] != symbol:
            raise ValueError("bingx_quote_route_mismatch")
        _, listing = _observed(root, binding["instrument"], paper.milliseconds())
        tick = bingx_quote(listing)
        if any(tick.get(k) != listing[k] for k in ("exchange", "environment", "symbol", "listingId", "revision")):
            raise ValueError("bingx_quote_identity_mismatch")
        return tick

    @wraps(manage_positions)
    def positions(db, state, errors, price_for=None, feed=None):
        def price(symbol):
            binding = state["positions"][symbol]["spec"].get("stockRoute")
            if binding and binding["source"] == "bingx":
                return book(binding, symbol)
            if isinstance(feed, stock_feed) and feed.candles.fetch == feed.bingx_last:
                return quote(symbol)
            return (price_for or paper.quote)(symbol)
        return manage_positions(db, state, errors, price, feed)

    @wraps(advance)
    def transition(db, state, key, wallet_id, gate, allowed, module):
        # Reversal closes may belong to a prior campaign or an inactive wallet.
        binding = state["reversal_pending"][key]["spec"].get("stockRoute")
        if binding and binding["source"] == "bingx":
            with bx.overrides(module, quote=partial(book, binding)):
                return advance(db, state, key, wallet_id, gate, allowed, module)
        return advance(db, state, key, wallet_id, gate, allowed, module)

    @wraps(cycle)
    def scoped(db, feed, root, gate=None, wallet_id=None):
        nonlocal wallet
        wallet = wallet_id
        universe = ((gate.policy().get("researchProfile") or {}).get(FIELD) if gate else None)
        issue = None
        if universe is not None:
            try:
                validate(universe)
                if universe["mode"] == "paper":
                    from .stock_catalog import refresh_native
                    try:
                        refresh_native(root, paper.milliseconds(), exchange=universe["source"])
                    except (ValueError, OSError) as exc:
                        issue = "Atualização do catálogo pendente. " + str(exc)[:180]
                original = feed
                for symbol in universe["instruments"]:
                    feed = stream(route(universe, symbol))
                    feed.crypto_feed = original
                if "crypto" in universe:
                    feed = stock_mixed.MixedFeed(original, feed, universe)
            except (KeyError, TypeError, ValueError) as exc:
                # The worker checks the selected profile before admitting
                # anything. Continue managing pre-existing positions.
                issue, universe = str(exc), None
        def entry_book(symbol):
            return book(feed.routes[symbol], symbol)

        bingx = universe is not None and universe["source"] == "bingx"
        with bx.overrides(paper, quote=entry_book) if bingx else nullcontext():
            report = cycle(db, feed, root, gate=gate, wallet_id=wallet_id)
        if issue:
            report["errors"].append(issue)
        if universe is not None:
            report["stockUniverse"] = universe
            report["venue"] = VENUES[universe["source"]]
        return report

    @wraps(admission)
    def approval(row, campaign_id, research=paper.DEFAULT_PROFILE):
        universe = research.get(FIELD)
        if universe is not None:
            try:
                if row["stockWorker"] != source_hash():
                    return False
                if row["symbol"] in universe.get("crypto", {}):
                    if not stock_mixed.matches_crypto(row, universe):
                        return False
                elif ("cryptoRevision" in row or row["stockRoute"] != route(universe, row["symbol"])
                      or row["stockCoverage"]["status"] != "ok"):
                    return False
            except (KeyError, TypeError, ValueError):
                return False
        elif "stockRoute" in row or "cryptoRevision" in row:
            return False
        return admission(row, campaign_id, research)

    @wraps(audit)
    def native_receipt(db, intent):
        # Native positions have their own producer, independent of Sweep.
        # Complete its original record inside the same transaction.
        audit(db, intent)
        spec = intent["spec"]
        if "stockRoute" in spec:
            db.execute("""UPDATE live_signals.decisions
                          SET original=json_set(original,'$.stockRoute',json(?),'$.bar_end',?)
                          WHERE campaign=? AND symbol=? AND bar_end=? AND entry_key=?
                          AND json_extract(original,'$.stockRoute') IS NULL""",
                       (json.dumps(spec["stockRoute"]), intent["bar_end"], spec["campaign_id"],
                        spec["symbol"], intent["bar_end"], intent["id"]))
            if spec["stockRoute"]["source"] == "bingx":
                db.execute("""UPDATE live_signals.decisions
                              SET original=json_remove(json_set(original,'$.reference_price',?),
                                                       '$.bybit_reference_price')
                              WHERE campaign=? AND symbol=? AND bar_end=? AND entry_key=?""",
                           (intent["reference_price"], spec["campaign_id"], spec["symbol"],
                            intent["bar_end"], intent["id"]))

    @wraps(trace)
    def native_trace(db, state, intent, *args, **kwargs):
        trace(db, state, intent, *args, **kwargs)
        binding = intent["spec"].get("stockRoute")
        if binding is not None:
            payload = json.dumps(binding)
            db.execute("UPDATE reversal_events SET value=json_set(value,'$.stockRoute',json(?)) WHERE id=?",
                       (payload, intent["id"]))
            db.execute("""UPDATE observations SET value=json_set(value,'$.stockRoute',json(?))
                          WHERE id=(SELECT MAX(id) FROM observations) AND json_extract(value,'$.entry_key')=?""",
                       (payload, intent["id"]))

    @wraps(history)
    def position_history(feed, spec):
        binding = spec.get("stockRoute")
        if binding is None and not isinstance(feed, stock_feed):
            return history(feed, spec)
        scoped = stream(binding) if binding else feed.crypto_feed
        producer = history(scoped, spec)

        class BoundHistory:
            def observe(self, root, spec, wallet, cursor, end, clock, catalog):
                if binding is None:
                    return producer.observe(root, spec, wallet, cursor, end, clock, scoped.update_catalog)
                if cursor >= end:
                    return []
                from quantinsight.market_data.stock_sessions import coverage
                from .stock_universe import compatible_revision
                listing = scoped.signal_listing(spec, clock())
                if not compatible_revision(binding["instrument"], listing):
                    raise ValueError("stock_native_listing_changed")
                reader = nullcontext()
                if binding["source"] == "bingx":
                    import sys
                    producer.candles.fetch = scoped.bingx_last
                    reader = bx.overrides(sys.modules[type(producer).__module__],
                                          factory_seed=partial(bx.factory_seed, binding["instrument"]))
                with reader, bx.native_context() if binding["source"] == "bingx" else nullcontext():
                    events = producer.observe(root, spec, wallet, cursor, end, clock, scoped.update_catalog)
                # Never admit a native signal computed across a partial session,
                # even if the upstream source publishes placeholder candles.
                start = max(spec["history_end_ms"], cursor - spec["warmup_bars"] * paper.STEP)
                if start < end:
                    rows = [dict(openMs=int(r[0]), availableAtMs=received)
                            for r, received in producer.rows(spec["symbol"], start, end, clock())]
                    view = coverage(listing, rows, start, end, paper.STEP, as_of_ms=clock())
                    if (view["status"] != "ok" or view["resetOpenMs"]
                            or view["validBars"] != (end-start)//paper.STEP):
                        raise ValueError("stock_producer_requires_contiguous_last")
                return events

        return BoundHistory()

    @wraps(enter)
    def admit(db, st, spec, sig, q, observation=None, **kwargs):
        binding = spec.get("stockRoute")
        if binding is None and "stockRoute" in sig:
            if observation is not None:
                observation["paper_entry_reason"] = "stock_route_missing_from_strategy"
            return False
        if binding is not None:
            from execution.stock_orders import admit_paper
            if "stockRoute" not in sig and spec.get("position_policy"):
                receipt = sig["receipts"][sig["side"]]["id"]
                pulse = next((p for p in st.get("reversal_pending", {}).values()
                              if p["id"] + ":open" == receipt and p["spec"] == spec
                              and p["wallet_id"] == wallet and p["side"] == sig["side"]
                              and p["bar_end"] == sig["bar_end"] and not p.get("exit_only")), None)
                if pulse:
                    paper.reversal.confirmed(pulse)
                    confirmation = dict(sig["receipts"][sig["side"]], outcome="PASS")
                    field = "reference_price" if binding["source"] == "bingx" else "bybit_reference_price"
                    sig = dict(sig, stockRoute=binding, **{field: pulse["reference_price"]},
                               receipts={sig["side"]: confirmation}, entry_receipt_id=pulse["event"])
            if sig.get("stockRoute") != binding or wallet != binding["accountId"]:
                reason = "stock_account_or_receipt_mismatch"
            elif spec.get("paper_execution", {}).get("entryMode") not in ("market", "ioc"):
                reason = "stock_requires_immediate_execution"
            else:
                reason = admit_paper(root, binding, sig, q, spec, dict(st, walletId=wallet), paper=paper)
            if reason:
                if observation is not None:
                    observation["paper_entry_reason"] = reason
                return False
        return enter(db, st, spec, sig, q, observation, **kwargs)

    @wraps(open_position)
    def opened(db, st, spec, sig, q, qty, price):
        position = open_position(db, st, spec, sig, q, qty, price)
        if "stockRoute" in spec:
            position.update(stockRoute=spec["stockRoute"])
            if position["exit_ms"] is not None:
                count = (position["exit_ms"]-sig["bar_end"]) // paper.STEP
                position.update(exit_ms=None, stockTimer=dict(fromMs=sig["bar_end"], bars=count,
                                                               observedBars=0, status="waiting"))
        return position

    @wraps(update)
    def manage(db, st, p, q, feed=None, **kwargs):
        binding = p["spec"].get("stockRoute")
        if binding is None and isinstance(feed, stock_feed):
            feed = feed.crypto_feed
        if binding is not None:
            from quantinsight.market_data.stock_sessions import session_at
            # Only the original venue's Paper book may manage this lot.
            # Revalidate identity and units independently of opening permissions.
            if (binding["mode"] != "paper" or binding["source"] not in VENUES
                    or binding["destination"] != binding["source"]
                    or binding["instrument"]["symbol"] != p["symbol"] or binding != p.get("stockRoute")):
                raise ValueError("stock_position_route_mismatch")
            _, listing = _observed(root, binding["instrument"], q["at"])
            _, target = _observed(root, binding["mapping"], q["at"])
            if binding["source"] == "bingx" and any(q.get(k) != target[k]
                    for k in ("exchange", "environment", "symbol", "listingId", "revision")):
                raise ValueError("bingx_position_quote_identity_mismatch")
            _timer(p, listing, target, stream(binding), q["at"])
            session = session_at(target, q["event"])
            p["stockSession"] = session
            if (session["state"] != "open" or session_at(target, q["at"])["state"] != "open"
                    or not target["canClose"] or (p["exit_ms"] is not None and q["event"] < p["exit_ms"])
                    or q["event"] > q["at"] or q["at"]-q["event"] > 1000):
                p["stockExitPending"] = p["exit_ms"] is not None and q["at"] >= p["exit_ms"]
                return
            p.pop("stockExitPending", None)
        result = update(db, st, p, q, feed, **kwargs)
        if binding is not None:
            for item in st["funding"]:
                if item["symbol"] == p["symbol"] and item["opened_ms"] == p["opened_ms"]:
                    item["stockRoute"] = binding
            if p["symbol"] not in st["positions"]:
                db.execute("""UPDATE trades SET value=json_set(value,'$.stockRoute',json(?))
                              WHERE symbol=? AND opened=?""", (json.dumps(binding), p["symbol"], p["opened_ms"]))
        return result

    @wraps(log_fill)
    def fill(db, sym, spec, *args, **kwargs):
        if "stockRoute" in spec:
            kwargs["stockRoute"] = spec["stockRoute"]
        return log_fill(db, sym, spec, *args, **kwargs)

    @wraps(ticket)
    def order(spec, *args, **kwargs):
        result = ticket(spec, *args, **kwargs)
        if "stockRoute" in spec:
            result["stockRoute"] = spec["stockRoute"]
        return result

    paper.Feed, paper.cycle, paper.approval = MonitorFeed, scoped, approval
    paper.shared_signal = shared
    paper.manage_positions, paper.reversal.advance = positions, transition
    paper.reconcile = bx.settlement_reader(paper)
    paper.reversal.publish_audit, paper.reversal.trace = native_receipt, native_trace
    paper.producers.history = position_history
    paper.enter, paper.open_position, paper.update_position = admit, opened, manage
    paper.log_fill, paper.paper_orders.ticket = fill, order
    paper.syfra_stocks = True
