"""Strategy Health v1. Same SQLite transaction as admission. No trading adapter or network."""

from bisect import bisect_right
from collections import defaultdict, deque
from contextlib import contextmanager, nullcontext
from decimal import Decimal as D
from functools import lru_cache
from hashlib import sha256
import hmac
import importlib.util
import json
import os
import sqlite3
from pathlib import Path
from time import perf_counter_ns

DAY = 86_400_000
# Statistical observation protocol only. No implicit USDT stop or historical DD extrapolation.
DEFAULT = dict(
    mode="observe",
    version=0,
    minTrades=30,
    window=30,
    days=30,
    persistence=2,
    cadenceMs=600000,
    maxAgeMs=90000,
    minPF=1,
    recoveryTrades=30,
    waitMs=DAY,
    recoveryPF=1,
    includeOpen=True,
)
LIMITS = ("loss", "drawdown", "campaignLoss", "walletLoss", "dailyLoss", "walletDD", "gross")
OPTIONS = ("maxStreak", "minExpectancy", "maxCost", "validUntil", "minAdherence")
HELD = ("Suspended", "Revalidating", "Retired")
ZERO = D(0)
# Invalidate pre-replay state and open-lot caches once, independently of policy revisions.
PERSISTENCE_VERSION = 2
STAT_FIELDS = (
    "window",
    "minTrades",
    "persistence",
    "minPF",
    "minExpectancy",
    "minAdherence",
    "maxCost",
    "maxStreak",
)


def encode(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=str
    )


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def number(value):
    if value is None:
        return None
    v = D(str(value))
    if not v.is_finite():
        raise ValueError("Non-finite health measure")
    return v


def total(values):
    result = ZERO
    for value in values:
        if value is None:
            return None
        result += number(value)
    return result


def live_scope(account):
    return digest(["live", account["venue"], account["env"], account["id"], account["uid"]])


def paper_scope(wallet):
    return digest(["paper", wallet or "default"])


@contextmanager
def atomic(db):
    # A SAVEPOINT also nests inside the existing Paper or Live reservation transaction.
    db.execute("SAVEPOINT health_write")
    try:
        yield
        db.execute("RELEASE health_write")
    except BaseException:
        db.execute("ROLLBACK TO health_write")
        db.execute("RELEASE health_write")
        raise


def exists(db):
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='health_policy'").fetchone()
    )


def install(db):
    for schema in (
        "health_policy(scope TEXT, campaign TEXT, revision INTEGER, body TEXT, PRIMARY KEY(scope,campaign))",
        "health_reference(id TEXT PRIMARY KEY, scope TEXT, campaign TEXT, strategy TEXT, first_ms INTEGER, body TEXT)",
        "health_state(scope TEXT, campaign TEXT, strategy TEXT, identity TEXT, body TEXT, PRIMARY KEY(scope,campaign,strategy))",
        "health_cache(scope TEXT PRIMARY KEY, campaign TEXT, stamp TEXT, at INTEGER, body TEXT)",
        "health_wallet(scope TEXT PRIMARY KEY, campaign TEXT, at INTEGER, body TEXT)",
        "health_event(id TEXT PRIMARY KEY, scope TEXT, campaign TEXT, strategy TEXT, at INTEGER, body TEXT)",
        "health_job(id TEXT PRIMARY KEY, scope TEXT, campaign TEXT, strategy TEXT, body TEXT)",
        "health_signal(scope TEXT, campaign TEXT, strategy TEXT, bar INTEGER, body TEXT, PRIMARY KEY(scope,campaign,strategy,bar))",
    ):
        db.execute("CREATE TABLE IF NOT EXISTS " + schema)
    db.execute("CREATE INDEX IF NOT EXISTS health_bars ON health_signal(scope,campaign,bar)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS health_due ON health_signal(scope,campaign,json_extract(body,'$.due')) WHERE json_extract(body,'$.kind')='signal'"
    )
    db.execute("CREATE INDEX IF NOT EXISTS health_timeline ON health_event(scope,campaign,at)")


def read(db, sql, values):
    row = db.execute(sql, values).fetchone()
    return json.loads(row[0]) if row else {}


def policy(db, key):
    return read(db, "SELECT body FROM health_policy WHERE scope=? AND campaign=?", key) or DEFAULT


def audit(db, key, strategy, at, event, **fields):
    item = dict(event=event, time=at, strategy=strategy, **fields)
    db.execute(
        "INSERT OR IGNORE INTO health_event VALUES(?,?,?,?,?,?)",
        (digest([key, item]), *key, strategy, at, encode(item)),
    )


def protocol(p):
    return digest({k: v for k, v in p.items() if k != "version"})


def validate(body):
    if set(body) - (set(DEFAULT) | set(LIMITS) | set(OPTIONS)):
        raise ValueError("Unknown health policy field")
    p = {**DEFAULT, **body}
    if p["mode"] not in ("observe", "paper", "live") or type(p["includeOpen"]) is not bool:
        raise ValueError("Invalid health policy")
    for k, v in p.items():
        if k in ("mode", "includeOpen"):
            continue
        if type(v) not in (int, float) or (number(v) <= 0 and k != "minExpectancy"):
            raise ValueError(k)
        if (
            type(DEFAULT.get(k)) is int
            and k not in ("minPF", "recoveryPF")
            or k in ("maxStreak", "validUntil")
        ) and type(v) is not int:
            raise ValueError(k)
    if p["minTrades"] < 2 or p["window"] < p["minTrades"] or p["persistence"] < 2 or p["recoveryTrades"] < 2:
        raise ValueError("Insufficient statistical policy")
    return p


def control(db, command, signature, now, *, destination):
    """Server only. No command transport from the panel. Exact destination and revision signed."""
    key = (command["scope"], command["campaign"])
    secret = os.environ.get("SYFRA_HEALTH_" + destination.upper() + "_KEY", "")
    if (
        destination not in ("paper", "live")
        or len(secret) < 32
        or command["destination"] != destination
        or not now <= command["expires"] <= now + 300000
        or not command["operator"]
        or not hmac.compare_digest(
            hmac.digest(secret.encode(), encode(command).encode(), "sha256").hex(), signature
        )
    ):
        raise PermissionError("Health authorization required")
    live = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='accounts'").fetchone())
    if live != (destination == "live"):
        raise PermissionError("Wrong ledger type")
    lock = nullcontext()
    if live:
        from .store import dispatch_lock

        bound = next(
            (
                a["id"]
                for a in db.execute("SELECT * FROM accounts WHERE campaign=? AND uid IS NOT NULL", (key[1],))
                if live_scope(a) == key[0]
            ),
            None,
        )
        if not bound:
            raise PermissionError("Inactive account or campaign")
        lock = dispatch_lock(db, bound)
    with lock, atomic(db):
        install(db)
        rev = command["revision"]
        old = policy(db, key)
        if type(rev) is not int or rev != old["version"] + 1:
            raise ValueError("Stale health revision")
        action = command["action"]
        p = dict(old, version=rev)
        sid = command.get("strategy")
        if action == "release-portfolio":
            wallet = read(db, "SELECT body FROM health_wallet WHERE scope=? AND campaign=?", key)
            if not wallet or wallet["current"] or not 0 <= now - (wallet["reconciled"] or 0) <= p["maxAgeMs"]:
                raise ValueError("Portfolio limits not cleared")
            db.execute(
                "UPDATE health_wallet SET body=json_set(body,'$.latch',json('[]')) WHERE scope=?", (key[0],)
            )
        elif action == "configure":
            p = validate(dict(command["policy"], version=rev))
            if p["mode"] not in ("observe", destination):
                raise PermissionError("Wrong destination")
        else:
            r = read(
                db, "SELECT body FROM health_state WHERE scope=? AND campaign=? AND strategy=?", (*key, sid)
            )
            if not r or r["id"] != command["identity"] or r["state"] == "Retired":
                raise ValueError("Inactive health identity")
            previous = r["state"]
            if action == "resume":
                wallet = read(db, "SELECT body FROM health_wallet WHERE scope=? AND campaign=?", key)
                if (
                    not r.get("returnReady")
                    or r["version"] != old["version"]
                    or r["reasons"]
                    or not wallet
                    or wallet["reasons"]
                    or not 0 <= now - (wallet["reconciled"] or 0) <= p["maxAgeMs"]
                ):
                    raise ValueError("Recovery not confirmed")
                r.update(state="Warming up", after=now, strikes=0, returnReady=False, since=now, causes=[])
            elif action in ("pause", "retire"):
                r.update(
                    state="Suspended",
                    since=now,
                    retire=action == "retire",
                    causes=[action],
                    returnReady=False,
                )
            elif action in ("revalidate", "remine") and previous in HELD:
                job = dict(
                    kind=action,
                    identity=r["id"],
                    start=command["start"],
                    end=command["end"],
                    priority=command["priority"],
                    budget=command["budget"],
                    protocol=protocol(old),
                    at=now,
                )
                if not now <= job["start"] < job["end"] or not all(
                    type(job[k]) is int and job[k] > 0 for k in ("priority", "budget")
                ):
                    raise ValueError("Expected a fresh window and positive budget")
                jid = digest([r["id"], action, job["start"], job["end"]])
                db.execute(
                    "INSERT OR IGNORE INTO health_job VALUES(?,?,?,?,?)", (jid, *key, sid, encode(job))
                )
                if action == "revalidate":
                    r.update(state="Revalidating", job=jid, returnReady=False)
            else:
                raise ValueError("Invalid transition")
            db.execute(
                "UPDATE health_state SET body=? WHERE scope=? AND campaign=? AND strategy=?",
                (encode(r), *key, sid),
            )
            audit(
                db, key, sid, now, action, previous=previous, state=r["state"], identity=r["id"], version=rev
            )
        db.execute("INSERT OR REPLACE INTO health_policy VALUES(?,?,?,?)", (*key, rev, encode(p)))
        audit(
            db,
            key,
            sid,
            now,
            "control",
            action=action,
            version=rev,
            policy=p,
            operator=digest(command["operator"]),
            request=digest(command),
        )


@lru_cache(maxsize=1)
def whatif():
    path = (
        Path(os.getenv("SYFRA_STRATEGY_RUNTIME_DIR", Path(__file__).resolve().parents[2] / "zustmme"))
        / "whatif.py"
    )
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("factory_whatif", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def measures(rows):
    pnl = [number(t.get("net")) for t in rows]
    known = sum(v is not None for v in pnl)
    data = dict(
        count=len(rows),
        known=known,
        fees=total(t.get("fee") for t in rows),
        funding=total(t.get("funding") for t in rows),
    )
    if known != len(rows):
        return dict(
            data, net=None, pf=None, expectancy=None, peak=None, dd=None, maxDD=None, win=None, streak=None
        )
    equity = peak = worst = gains = losses = ZERO
    streak = wins = 0
    for value in pnl:
        equity += value
        peak = max(peak, equity)
        worst = max(worst, peak - equity)
        gains += max(value, ZERO)
        losses -= min(value, ZERO)
        wins += value > 0
        streak = streak + 1 if value < 0 else 0
    return dict(
        data,
        net=equity,
        pf=gains / losses if losses else None,
        peak=peak,
        dd=peak - equity,
        maxDD=worst,
        streak=streak,
        win=D(wins) * 100 / known if known else None,
        expectancy=equity / known if known else None,
    )


def performance(trades, now, p, after=0, *, ordered=False):
    """Measure the same chronological ledger used for the cursor and statistical windows."""
    rows = trades if ordered else sorted(trades, key=lambda t: (t["closed"], t["id"]))
    full = measures(rows)
    test = None
    if full["count"] >= 2 and full["count"] == full["known"] and whatif():
        test = whatif().evaluate(
            [r["net"] for r in rows],
            {"tests": [{"mode": "informative", "removeCount": 1}]},
            scope="observed_closed",
        )["tests"][0]
    return dict(
        full=full,
        # Resuming restarts statistical sampling only. Financial limits and
        # attribution still cover all closures since the campaign started.
        recent=measures([r for r in rows[-p["window"] :] if r["closed"] > after]),
        period=measures([r for r in rows if now - p["days"] * DAY < r["closed"] <= now]),
        withoutBest=test and test["net"],
        lastClose=rows[-1]["closed"] if rows else None,
    )


def limit(reasons, name, value, p):
    if name in p:
        if value is None:
            reasons.append("missing " + name)
        elif number(value) >= number(p[name]):
            reasons.append(name)


def portfolio(previous, sample, p, now):
    equity = number(sample.get("equity"))
    flow = number(sample.get("flows"))
    # flows is a cumulative, independently reconciled external cash-flow series.
    adjusted = equity - flow if equity is not None and flow is not None else None
    base = number(previous.get("base"))
    peak = number(previous.get("peak"))
    daily = number(previous.get("dailyBase")) if previous.get("day") == now // DAY else None
    if adjusted is not None:
        if base is None:
            base = adjusted
        if daily is None:
            daily = adjusted
        peak = max(peak, adjusted) if peak is not None else adjusted

    def loss(ref):
        return max(ZERO, ref - adjusted) if adjusted is not None and ref is not None else None

    risk = dict(
        base=base,
        peak=peak,
        dailyBase=daily,
        day=now // DAY,
        equity=equity,
        adjusted=adjusted,
        walletLoss=loss(base),
        dailyLoss=loss(daily),
        walletDD=loss(peak),
        gross=sample.get("gross"),
        netExposure=sample.get("netExposure"),
        margin=sample.get("margin"),
        at=now,
        reconciled=sample.get("reconciled"),
        mode=p["mode"],
        version=p["version"],
    )
    reasons = []
    if not risk["reconciled"] or not 0 <= now - risk["reconciled"] <= p["maxAgeMs"] or equity is None:
        reasons.append("stale account")
    if sample.get("divergent"):
        reasons.append("unreconciled positions")
    for field in ("walletLoss", "dailyLoss", "walletDD", "gross"):
        limit(reasons, field, risk[field], p)
    risk["reasons"] = reasons
    return risk


def statistical_reasons(recent, p, adherence=None):
    bad = []
    for metric, name in (("pf", "minPF"), ("expectancy", "minExpectancy"), ("adherence", "minAdherence")):
        value = adherence if metric == "adherence" else recent[metric]
        if name in p and value is not None and number(value) < number(p[name]):
            bad.append(name)
    limit(bad, "maxStreak", recent["streak"], p)
    limit(bad, "maxCost", recent["fees"], p)
    return bad


def _stat_windows(rows, first, start, p):
    """Yield one statistical sample per eligible prefix, in linear time and bounded space."""
    size = p["window"]
    window = deque()
    gains = losses = fees = ZERO
    unknown = missing_fees = streak = 0
    for i in range(max(first, start - size + 1), len(rows)):
        if len(window) == size:
            net, fee = window.popleft()
            if net is None:
                unknown -= 1
            elif net < 0:
                losses += net
            else:
                gains -= net
            if fee is None:
                missing_fees -= 1
            else:
                fees -= fee
        net = number(rows[i].get("net"))
        fee = number(rows[i].get("fee")) if "maxCost" in p else ZERO
        window.append((net, fee))
        if net is None:
            unknown += 1
        elif net < 0:
            losses -= net
        else:
            gains += net
        streak = min(streak + 1, size) if net is not None and net < 0 else 0
        if fee is None:
            missing_fees += 1
        else:
            fees += fee
        if i >= start and not unknown and len(window) >= p["minTrades"]:
            yield (
                i,
                dict(
                    pf=gains / losses if losses else None,
                    expectancy=(gains - losses) / len(window),
                    streak=streak,
                    fees=None if missing_fees else fees,
                ),
            )


def _closed_cursor(version, closed, after):
    return digest([PERSISTENCE_VERSION, version, closed, after])


def _persistence(old, rows, metrics, p, rules, after):
    """Continue an unchanged ledger prefix. Rebuild votes on corrections or backfills."""
    boundary = max(after, old.get("votesAfter", 0))
    if old.get("statRules", rules) != rules:
        # New thresholds may use the existing window, but cannot cast votes for prior observations.
        boundary = max(boundary, old["at"])
    first = bisect_right(rows, after, key=lambda t: t["closed"])
    start = bisect_right(rows, boundary, lo=first, key=lambda t: t["closed"])
    count = old.get("full", {}).get("count", 0)
    strikes = 0
    hit = old.get("persistenceHit") if old.get("state") in HELD else None
    if (
        count
        and start <= count <= len(rows)
        and old.get("statRules") == rules
        and old["cursor"] == _closed_cursor(old["version"], rows[:count], after)
    ):
        start, strikes = count, old["strikes"]

    if start < len(rows) and len(rows) - first >= p["minTrades"]:
        # The usual single new close already has its window in performance().
        recent = metrics["recent"]
        if start == len(rows) - 1:
            samples = ((start, recent),) if recent["known"] == recent["count"] else ()
        else:
            samples = _stat_windows(rows, first, start, p)
        for i, sample in samples:
            bad = statistical_reasons(sample, p)
            strikes = strikes + 1 if bad else 0
            if hit is None and strikes >= p["persistence"]:
                # A later good window can reset the streak, never undo the first breach.
                hit = dict(closed=rows[i]["closed"], ordinal=i + 1, reasons=bad, pf=sample["pf"])
    return dict(strikes=strikes, persistenceHit=hit, votesAfter=boundary, statRules=rules)


def evaluate(previous, metrics, ref, risk, p, now):
    a, recent = metrics["full"], metrics["recent"]
    state = previous.get("state")
    reasons = []
    limit(reasons, "loss", -metrics["result"] if metrics["result"] is not None else None, p)
    limit(reasons, "drawdown", a["dd"], p)
    data = []
    if a["known"] < a["count"] or metrics["result"] is None:
        data.append("incomplete accounting")
    if ref.get("pf") is None or not ref.get("trades"):
        data.append("no Factory comparison")
    if recent["pf"] is None:
        data.append("PF unavailable")
    if risk["reasons"]:
        data.append("portfolio alert")
    if "minAdherence" in p and metrics.get("adherence") is None:
        data.append("adherence unavailable")
    enough = recent["count"] >= p["minTrades"] and recent["known"] == recent["count"]
    bad = statistical_reasons(recent, p, metrics.get("adherence")) if enough else []
    if "validUntil" in p and now >= p["validUntil"]:
        reasons.append("expired")
    hit = metrics.get("persistenceHit")
    if previous.get("retire") and not metrics["positions"]:
        new = "Retired"
    elif state in HELD:
        new = state
    elif reasons or hit:
        new = "Suspended"
    elif not enough:
        new = "Warming up"
    elif bad or data or risk["reasons"]:
        new = "Watchlist"
    else:
        new = "Healthy"
    since = previous.get("since", now) if new == state else now
    causes = []
    if state in HELD:
        causes = previous.get("causes", [])
    elif new in HELD:
        causes = reasons + (hit["reasons"] if hit else bad)
    return dict(
        metrics,
        state=new,
        since=since,
        at=now,
        data=data,
        causes=causes,
        reasons=reasons + bad + list(risk["reasons"]),
        statistical=bad,
        after=previous.get("after", 0),
        retire=previous.get("retire", False),
        job=previous.get("job"),
        returnReady=False,
    )


def reference(spec, profile):
    gains = number(spec.get("net_gains_usdt"))
    losses = number(spec.get("net_losses_usdt"))
    return dict(
        pf=gains / losses if losses and losses > 0 and gains is not None else None,
        trades=spec.get("trades"),
        dd=spec.get("max_drawdown_fraction"),
        version=spec.get("rule_version") or profile.get("rule_version"),
        minutes=spec.get("sweep_minutes") or profile.get("sweep_minutes"),
        start=profile.get("oos_start"),
        end=profile.get("oos_end_exclusive"),
        source=spec["symbol"],
        model=digest(
            [
                spec.get("strategy_def"),
                profile.get("model"),
                spec.get("strategy_parameters"),
                spec.get("rule_hash"),
                spec.get("hold_bars"),
                spec.get("history_sha256"),
                *([spec["stockRoute"]] if "stockRoute" in spec else []),
                *([spec["backtest_leverage"], spec.get("leverage_by_side"), spec.get("liquidation_model")]
                  if spec.get("backtest_leverage") else []),
                *([spec["roi_exit"], spec.get("roi_history"), spec.get("execution_sha256"),
                   profile.get("research_profile", {}).get("exitPolicy")] if spec.get("roi_exit") else []),
            ]
        ),
    )


def freeze(spec, profile):
    # No arbitrary fields (keys, environment or transport configuration) in projections.
    fields = (
        "symbol",
        "strategy_id",
        "rule_version",
        "strategy_def",
        "strategy_parameters",
        "hold_bars",
        "quantity_step",
        "fixed_quote_usdt",
        "sweep_minutes",
        "trades",
        "history_sha256",
        "history_start_ms",
        "history_end_ms",
        "rule_hash",
        "fee_bps",
        "slippage_bps",
        "net_gains_usdt",
        "net_losses_usdt",
        "max_drawdown_fraction",
        "final_equity",
        "backtest_leverage",
        "leverage_by_side",
        "liquidation_model",
        "liquidations",
        "whatIf",
        "roi_exit",
        "roi_statistics",
        "roi_history",
        "execution_sha256",
        "monte_carlo",
        "loss_distribution",
        "expectancy",
        "stockRoute",
        "stockCoverage",
    )
    return dict(
        factory={k: spec[k] for k in fields if k in spec},
        profile={
            k: profile[k]
            for k in (
                "oos_start",
                "oos_end_exclusive",
                "research_profile",
                "model",
                "rule_version",
                "sweep_minutes",
                "initial_capital_usdt",
                "revision",
            )
            if k in profile
        },
    )


def checkpoint(db, key, now, approved, profile, rows, sample):
    """Evaluate a reconciled snapshot. All amounts stay decimal until display."""
    start = perf_counter_ns()
    scope, campaign = key
    with atomic(db):
        if not exists(db):
            install(db)
        p = policy(db, key)
        rules = digest({field: p.get(field) for field in STAT_FIELDS})
        last = read(db, "SELECT body FROM health_wallet WHERE scope=?", (scope,))
        if last.get("at", 0) > now or (last.get("reconciled") or 0) > (sample.get("reconciled") or now):
            raise ValueError("Out of order health snapshot")
        risk = portfolio(last, sample, p, now)
        groups = defaultdict(list)
        seen = set()
        for t in rows:
            if t["id"] in seen or t.get("campaign") != campaign or (t.get("closed") or now) > now:
                continue
            seen.add(t["id"])
            groups[t["strategy"]].append(t)
        cached = sample.get("cached", False) and last.get("version") == p["version"]
        previous = {
            sid: json.loads(body)
            for sid, body in db.execute(
                "SELECT strategy,body FROM health_state WHERE scope=? AND campaign=?", key
            )
        }
        prepared = []
        for spec in approved:
            sid = spec["strategy_id"]
            ref = reference(spec, profile)
            symbol = spec.get("destination", spec["symbol"])
            frozen = freeze(spec, profile)
            ident = digest([key, sid, symbol, frozen])
            old = previous.get(sid, {})
            if old.get("id") != ident:
                db.execute(
                    "INSERT OR IGNORE INTO health_reference VALUES(?,?,?,?,?,?)",
                    (ident, *key, sid, now, encode(frozen)),
                )
            # A changed model under the same logical key needs a new campaign or
            # explicit lot lineage. Never move the old model's result to the new one.
            ambiguous = old.get("ambiguous", False) or bool(old and old["id"] != ident)
            trades = groups.get(sid, [])
            ambiguous |= any(t["symbol"] != symbol for t in trades)
            closed = sorted(
                (t for t in trades if t.get("closed") and not ambiguous), key=lambda t: (t["closed"], t["id"])
            )
            opened = [t for t in trades if not t.get("closed")]
            since = old.get("after", 0)
            version = old["cursor"] if cached else _closed_cursor(p["version"], closed, since)
            if cached or old.get("cursor") == version and now - old["checkpoint"] < p["cadenceMs"]:
                metrics = {
                    k: old[k]
                    for k in (
                        "full",
                        "recent",
                        "period",
                        "withoutBest",
                        "lastClose",
                        "checkpoint",
                        "strikes",
                        "persistenceHit",
                        "statRules",
                        "votesAfter",
                    )
                }
            else:
                metrics = performance(closed, now, p, since, ordered=True)
                metrics.update(_persistence(old, closed, metrics, p, rules, since))
                metrics["checkpoint"] = now
            marked = total(t.get("open") for t in opened)
            realized = total([metrics["full"]["net"], *(t.get("booked") for t in opened)])
            if ambiguous:
                marked = realized = None
            metrics.update(
                id=ident,
                strategy=sid,
                symbol=symbol,
                ref=ref,
                cursor=version,
                ambiguous=ambiguous,
                positions=len(opened),
                open=marked,
                realized=realized,
                lastId=old.get("lastId") if cached else closed[-1]["id"] if closed else None,
                result=total([realized, marked if p["includeOpen"] else 0]),
            )
            prepared.append((sid, old, metrics, ref))
        pnl = total(m["result"] for _, _, m, _ in prepared)
        if (cached and last.get("unlinked")) or groups.keys() - {s for s, *_ in prepared}:
            risk["unlinked"] = True
            pnl = None
        risk["campaignResult"] = pnl
        limit(risk["reasons"], "campaignLoss", -pnl if pnl is not None else None, p)
        # Preserve portfolio financial breaches until a signed revision plus clean reconciliation.
        risk["current"] = list(risk["reasons"])
        prior = [r for r in last.get("latch", []) if last.get("campaign") == campaign or r != "campaignLoss"]
        risk["latch"] = sorted(set(prior + [r for r in risk["reasons"] if r in LIMITS]))
        risk["reasons"] += [r for r in risk["latch"] if r not in risk["reasons"]]
        risk.update(
            campaign=campaign,
            cursor=sample.get("cursor"),
            unassigned=sample.get("unassigned"),
            policy=p,
            revision=digest([p, sorted(m["id"] for _, _, m, _ in prepared)]),
        )
        for sid, old, metrics, ref in prepared:
            r = evaluate(old, metrics, ref, risk, p, now)
            if r["ambiguous"]:
                r["data"].append("ambiguous revision")
                r["reasons"].append("ambiguous revision")
            if r["state"] == "Revalidating" and r["job"] and not r["retire"]:
                job = read(db, "SELECT body FROM health_job WHERE id=?", (r["job"],))
                if (
                    job
                    and job["identity"] == r["id"]
                    and job["protocol"] == protocol(p)
                    and now >= max(job["end"], r["since"] + p["waitMs"])
                ):
                    evidence = [
                        json.loads(v)
                        for (v,) in db.execute(
                            "SELECT body FROM health_signal WHERE scope=? AND campaign=? AND strategy=? AND bar>=? AND bar<? ORDER BY bar",
                            (*key, sid, job["start"], job["end"]),
                        )
                    ]
                    passed = measures(
                        [
                            e
                            for e in evidence
                            if e.get("identity") == r["id"]
                            and e.get("received", now + 1) <= now
                            and e.get("exitAt", now + 1) < job["end"]
                            and e.get("net") is not None
                            and e.get("market") == "destination"
                        ]
                    )
                    r["recovery"] = passed
                    # A held strategy cannot accrue new actual trades. A complete
                    # prospective replay may supersede only its statistical flags.
                    active = [reason for reason in r["reasons"] if reason not in r["statistical"]]
                    r["returnReady"] = bool(
                        not active
                        and not r["data"]
                        and len(evidence) == passed["count"]
                        and passed["count"] >= p["recoveryTrades"]
                        and passed["pf"] is not None
                        and passed["pf"] >= number(p["recoveryPF"])
                        and passed["net"] > 0
                        and not statistical_reasons(passed, p)
                    )
                    if r["returnReady"]:
                        r["reasons"] = active
            r.update(
                version=p["version"], proposed=r["state"] in HELD or bool(risk["reasons"]) or r["ambiguous"]
            )
            r["blocked"] = p["mode"] != "observe" and r["proposed"]
            if any(
                old.get(k) != r[k] for k in ("state", "reasons", "blocked", "version", "id", "returnReady")
            ):
                audit(
                    db,
                    key,
                    sid,
                    now,
                    "transition",
                    previous=old.get("state"),
                    state=r["state"],
                    identity=r["id"],
                    version=p["version"],
                    proposed=r["proposed"],
                    applied=r["blocked"],
                    reasons=list(dict.fromkeys(r["causes"] + r["reasons"]))
                    if r["state"] == "Suspended"
                    else r["reasons"],
                    limits=p,
                    net=r["result"],
                    dd=r["full"]["dd"],
                    pf=r["recent"]["pf"],
                    strikes=r["strikes"],
                    persistenceHit=r["persistenceHit"],
                    source="ledger",
                    returnReady=r["returnReady"],
                )
            db.execute(
                "INSERT OR REPLACE INTO health_state VALUES(?,?,?,?,?)", (*key, sid, r["id"], encode(r))
            )
        active = [sid for sid, *_ in prepared]
        for sid in previous.keys() - set(active):
            db.execute(
                "UPDATE health_state SET body=json_set(body,'$.inactive',1) WHERE scope=? AND campaign=? AND strategy=?",
                (*key, sid),
            )
        if "stamp" in sample and not sample["stamp"]:
            db.execute("DELETE FROM health_cache WHERE scope=?", (scope,))
        if sample.get("stamp") and not cached:
            db.execute(
                "INSERT OR REPLACE INTO health_cache VALUES(?,?,?,?,?)",
                (*key, sample["stamp"], now, encode(sample.get("cache", {}))),
            )
        risk.update(elapsedMs=(perf_counter_ns() - start) / 1e6)
        db.execute("INSERT OR REPLACE INTO health_wallet VALUES(?,?,?,?)", (*key, now, encode(risk)))
    return risk


def admission(db, key, strategy, bar, now, *, stage="select", signal=None, target=None, extra=0):
    """Only an additional veto. No dispatch, exit, allocation or venue permission here."""
    if not exists(db):
        return None
    p = policy(db, key)
    r = read(
        db, "SELECT body FROM health_state WHERE scope=? AND campaign=? AND strategy=?", (*key, strategy)
    )
    wallet = read(db, "SELECT body FROM health_wallet WHERE scope=? AND campaign=?", key)
    reasons = list(r.get("reasons", []))
    if (
        not r
        or r.get("inactive")
        or r["version"] != p["version"]
        or not wallet
        or not wallet.get("reconciled")
        or not 0 <= now - (wallet.get("reconciled") or 0) <= p["maxAgeMs"]
    ):
        reasons.append("checkpoint unavailable")
    if r and bar <= r["after"]:
        reasons.append("consumed signal")
    if target and r and target != r["symbol"]:
        reasons.append("destination changed")
    if "gross" in p and extra:
        limit(reasons, "gross", total([wallet.get("gross"), extra]), p)
    if "validUntil" in p and now >= p["validUntil"]:
        reasons.append("expired")
    proposed = r.get("proposed", False) or r.get("state") in HELD or len(reasons) > len(r.get("reasons", []))
    applied = proposed and p["mode"] != "observe"
    if signal and signal.get("seq") is not None and __package__:
        from . import health_capture
        health_capture.stage("health", proposed=proposed, applied=applied, version=p["version"])
    if signal and r:
        item = dict(
            seq=signal.get("seq"),
            strategy=strategy,
            identity=r["id"],
            symbol=r["symbol"],
            bar=bar,
            time=now,
            receipt=digest(signal.get("receipt")),
            side=signal.get("side"),
            sourcePrice=signal.get("price"),
            delay=now - bar,
            version=p["version"],
            proposed=proposed,
            applied=applied,
            reasons=reasons,
            due=signal.get("due"),
            quantity=signal.get("quantity"),
            slots=signal.get("slots"),
            paperLeverage=signal.get("paperLeverage"),
            feeBps=signal.get("feeBps"),
            slipBps=signal.get("slipBps"),
            kind="signal",
        )
        db.execute(
            "INSERT OR IGNORE INTO health_signal VALUES(?,?,?,?,?)", (*key, strategy, bar, encode(item))
        )
    if proposed and (signal or applied):
        audit(
            db,
            key,
            strategy,
            now,
            "admission",
            stage=stage,
            bar=bar,
            reasons=reasons,
            version=p["version"],
            proposed=True,
            applied=applied,
            state=r.get("state"),
        )
    if applied:
        return "Health v%d · %s" % (p["version"], ", ".join(reasons) or r["state"])
    return None


def mark_shadow(db, key, symbol, at, price, *, market="source"):
    """Only exact horizon marks. No extrapolated candles, execution or collateral."""
    if price is None or number(price) <= 0:
        return
    for sid, bar, raw in db.execute(
        """SELECT strategy,bar,body FROM health_signal
          WHERE scope=? AND campaign=? AND json_extract(body,'$.due')=? AND json_extract(body,'$.symbol')=?
          AND json_extract(body,'$.kind')='signal' AND json_extract(body,'$.proposed')=1""",
        (*key, at, symbol),
    ):
        s = json.loads(raw)
        if any(s.get(k) is None for k in ("sourcePrice", "feeBps", "slipBps", "quantity")):
            continue
        direction = 1 if s["side"] == "long" else -1
        slippage = number(s["slipBps"]) / 10000
        entry = number(s["sourcePrice"]) * (1 + direction * slippage)
        exit_price = number(price) * (1 - direction * slippage)
        qty = number(s["quantity"])
        fee = qty * (entry + exit_price) * number(s["feeBps"]) / 10000
        s.update(
            kind="shadow",
            market=market,
            entry=entry,
            exit=exit_price,
            exitAt=at,
            fee=fee,
            netBeforeFunding=qty * direction * (exit_price - entry) - fee,
        )
        with atomic(db):
            db.execute(
                "UPDATE health_signal SET body=? WHERE scope=? AND campaign=? AND strategy=? AND bar=? AND body=?",
                (encode(s), *key, sid, bar, raw),
            )


def settle_simulation(db, key, strategy, bar, simulation, received):
    """Link an isolated replay by identity and receipt. It cannot authorize a return."""
    with atomic(db):
        where = (*key, strategy, bar)
        item = read(
            db, "SELECT body FROM health_signal WHERE scope=? AND campaign=? AND strategy=? AND bar=?", where
        )
        if (
            not item
            or not item["proposed"]
            or simulation["identity"] != item["identity"]
            or simulation["receipt"] != item["receipt"]
            or simulation["side"] != item["side"]
            or simulation["symbol"] != item["symbol"]
            or not item["time"] <= simulation["entryAt"] < simulation["exitAt"] <= received
            or not simulation["evidence"]
            or simulation["quantity"] is None
        ):
            raise ValueError("No matched forward replay")
        settled = digest(simulation)
        if item.get("settled"):
            if item["settled"] != settled:
                raise ValueError("Conflicting replay")
            return
        qty, entry, exit_price, fees, funding = [
            number(simulation[k]) for k in ("quantity", "entry", "exit", "fee", "funding")
        ]
        if None in (qty, entry, exit_price, fees, funding) or min(qty, entry, exit_price) <= 0 or fees < 0:
            raise ValueError("Incomplete costs or fills")
        sign = 1 if item["side"] == "long" else -1
        net = sign * qty * (exit_price - entry) - fees + funding
        item.update(
            kind="shadow",
            market="destination",
            settled=settled,
            received=received,
            entry=entry,
            exit=exit_price,
            quantity=qty,
            entryAt=simulation["entryAt"],
            exitAt=simulation["exitAt"],
            fee=fees,
            funding=funding,
            net=net,
            netBeforeFunding=net - funding,
        )
        db.execute(
            "UPDATE health_signal SET body=? WHERE scope=? AND campaign=? AND strategy=? AND bar=?",
            (encode(item), *where),
        )
        audit(
            db,
            key,
            strategy,
            received,
            "simulation",
            identity=item["identity"],
            receipt=item["receipt"],
            evidence=settled,
            net=net,
        )
        db.execute("UPDATE health_wallet SET body=json_set(body,'$.cursor',null) WHERE scope=?", (key[0],))


def projection(db, scope, at, campaign=None):
    if not exists(db):
        return None
    risk = read(db, "SELECT body FROM health_wallet WHERE scope=?", (scope,))
    if not risk or (risk.get("reconciled") or risk["at"]) > at or (campaign and campaign != risk["campaign"]):
        return None
    key = scope, risk["campaign"]
    # Position snapshots precede the worker decision by a few ms. Decisions
    # referring to that same reconciliation belong to this published version.
    at = max(at, risk["at"])
    items = [
        json.loads(v)
        for (v,) in db.execute(
            "SELECT body FROM health_state WHERE scope=? AND campaign=? ORDER BY strategy", key
        )
    ]
    events = [
        json.loads(v)
        for (v,) in db.execute(
            "SELECT body FROM health_event WHERE scope=? AND campaign=? AND at<=? ORDER BY at DESC,rowid DESC LIMIT 500",
            (*key, at),
        )
    ]
    signals = [
        json.loads(v)
        for (v,) in db.execute(
            "SELECT body FROM health_signal WHERE scope=? AND campaign=? AND bar<=? ORDER BY bar DESC LIMIT 500",
            (*key, at),
        )
    ]
    stats = {
        sid: (count, last)
        for sid, count, last in db.execute(
            "SELECT strategy,count(*),max(bar) FROM health_signal WHERE scope=? AND campaign=? AND bar<=? GROUP BY strategy",
            (*key, at),
        )
    }
    for r in items:
        r["signalCount"], r["lastSignal"] = stats.get(r["strategy"], (0, None))
    return dict(risk=risk, items=items, events=events, signals=signals, authorization="none")


def positions_sample(positions):
    legs = []
    margin = []
    for t in positions:
        qty, mark = number(t.get("quantity")), number(t.get("markPrice"))
        legs.append(None if not qty or not mark else abs(qty * mark) * (1 if t["side"] == "long" else -1))
        margin.append(t.get("initialMargin"))
    return dict(
        gross=total(abs(v) if v is not None else None for v in legs),
        netExposure=total(legs),
        margin=total(margin),
    )


def marked(side, mark, entry, qty):
    if not mark or not entry or not qty:
        return None
    return (number(mark) - number(entry)) * number(qty) * (1 if side == "long" else -1)


def refresh(db, key, now, sample):
    if not exists(db):
        return False
    last = read(db, "SELECT body FROM health_wallet WHERE scope=? AND campaign=?", key)
    p = policy(db, key)
    if (
        not last
        or sample["cursor"] != last.get("cursor")
        or p["version"] != last["version"]
        or now // DAY != last["day"]
        or not 0 <= now - last["at"] < p["cadenceMs"]
        or last["reasons"]
        or number(sample["equity"]) != number(last["equity"])
        or not last.get("reconciled")
        or now < last["reconciled"]
        or not sample.get("reconciled")
        or not 0 <= now - sample["reconciled"] <= p["maxAgeMs"]
        or last["at"] < p.get("validUntil", 0) <= now
    ):
        return False
    # A standalone UPDATE implicitly starts a transaction on Paper's connection.
    # Release our own savepoint before the reversal adapter takes BEGIN IMMEDIATE.
    with atomic(db):
        db.execute(
            "UPDATE health_wallet SET body=json_set(body,'$.reconciled',?) WHERE scope=? AND campaign=? AND at=?",
            (sample["reconciled"], *key, last["at"]),
        )
    return True


def cached_history(db, key, sample, history, now):
    # Marks can move on every tick. Only ledger changes, identity changes and
    # statistical checkpoints need the closed history. Retain only open lots.
    p = policy(db, key) if exists(db) else DEFAULT
    sample["stamp"] = digest([PERSISTENCE_VERSION, history, p["version"]])
    sample["cursor"] = digest([sample["stamp"], sample["cursor"]])
    if not exists(db):
        return None
    row = db.execute(
        "SELECT at,body FROM health_cache WHERE scope=? AND campaign=? AND stamp=?", (*key, sample["stamp"])
    ).fetchone()
    if not row or not 0 <= now - row[0] < p["cadenceMs"]:
        return None
    sample["cached"] = True
    return json.loads(row[1])


def paper_checkpoint(db, wallet, now, approved, profile, campaign, state, equity):
    from datetime import datetime

    key = paper_scope(wallet), campaign
    positions = list(state["positions"].values())
    sample = positions_sample(
        [dict(t, markPrice=t.get("mark_price"), initialMargin=t.get("margin_usdt")) for t in positions]
    )
    sample.update(
        equity=equity,
        flows=0,
        reconciled=min([now] + [t.get("mark_at_ms", 0) for t in positions]),
        cursor=digest([{k: v for k, v in t.items() if k not in ("spec", "mark_at_ms")} for t in positions]),
    )
    cache = cached_history(
        db,
        key,
        sample,
        [db.execute("SELECT max(rowid) FROM trades").fetchone()[0], state["funding"], approved, profile],
        now,
    )
    if cache is not None and refresh(db, key, now, sample):
        optional_baseline(paper_baseline, db, key, now, approved, state, equity)
        return
    pending = {(f["symbol"], f["opened_ms"]) for f in state["funding"]}
    rows = []
    for (raw,) in () if cache is not None else db.execute("SELECT value FROM trades"):
        t = json.loads(raw)
        closed = int(datetime.fromisoformat(t["closed_at"]).timestamp() * 1000)
        net = total([t.get("net_before_funding"), t.get("funding_usdt")])
        if (t["symbol"], t["opened_ms"]) in pending:
            net = None
        rows.append(
            dict(
                id=encode([t["symbol"], t["opened_ms"]]),
                strategy=t.get("strategy_id"),
                campaign=t.get("campaign_id"),
                symbol=t["symbol"],
                closed=closed,
                net=net,
                funding=t.get("funding_usdt"),
                fee=t.get("fees_usdt"),
            )
        )
    for t in positions:
        booked = total([t.get("exit_realized", 0), -number(t["entry_fee"]), t["funding_posted"]])
        rows.append(
            dict(
                id=encode([t["symbol"], t["opened_ms"]]),
                strategy=t.get("strategy_id"),
                campaign=t.get("campaign_id"),
                symbol=t["symbol"],
                booked=None if (t["symbol"], t["opened_ms"]) in pending else booked,
                open=marked(t["side"], t.get("mark_price"), t["price"], t["quantity"]),
            )
        )
    result = checkpoint(db, key, now, approved, profile, rows, sample)
    optional_baseline(paper_baseline, db, key, now, approved, state, equity)
    return result


def optional_baseline(fn, *args):
    # Diagnostics must never invalidate a completed Health checkpoint or modify admission.
    try:
        fn(*args)
    except (sqlite3.Error, ValueError, ArithmeticError, TypeError, KeyError, IndexError):
        return


def paper_baseline(db, key, now, approved, state, equity):
    """Freeze the first funded, flat Observe checkpoint. Never manufacture a past start."""
    if (not approved or state["positions"] or state["funding"] or state.get("pending_entries")
            or not state.get("cash") or number(equity) != number(state["cash"]) or number(equity) <= 0):
        return
    freeze_baseline(db, key, now, state["cash"], approved[0].get("max_positions"), "paper")


def freeze_baseline(db, key, now, initial, slots, revision):
    with atomic(db):
        db.execute("""CREATE TABLE IF NOT EXISTS health_forward_base(
            scope TEXT, campaign TEXT, body TEXT, PRIMARY KEY(scope,campaign))""")
        if db.execute("SELECT 1 FROM health_forward_base WHERE scope=? AND campaign=?", key).fetchone():
            return
        p = policy(db, key)
        if p["mode"] != "observe":
            return
        current = read(db, "SELECT body FROM health_wallet WHERE scope=? AND campaign=?", key)
        if not current or current.get("divergent") or current.get("unassigned") or current.get("unlinked"):
            return
        cursor = db.execute("SELECT coalesce(max(rowid),0) FROM health_signal").fetchone()[0]
        base = dict(at=now, cursor=cursor, initial=initial, version=p["version"], revision=revision,
                    policy=digest(p), slots=slots)
        db.execute("INSERT INTO health_forward_base VALUES(?,?,?)", (*key, encode(base)))


def shadow_terms(spec, price, bar):
    route = spec.get("stockRoute")
    if route and (not route.get("mapping") or route["source"] != route["destination"]):
        # A source LAST is not an executable price on a different book.
        price = None
    nominal = number(spec.get("fixed_quote_usdt"))
    step = number(spec.get("quantity_step"))
    hold = spec.get("hold_bars")
    qty = None
    if price and nominal and step and number(price) > 0:
        qty = (nominal / number(price) // step) * step
    return dict(
        **({"stockRoute": route} if route else {}),
        price=price,
        quantity=qty,
        feeBps=spec.get("fee_bps"),
        slipBps=spec.get("slippage_bps"),
        due=bar + hold * spec.get("sweep_minutes", 15) * 60000 if hold and not route else None,
    )


def paper_veto(db, wallet, spec, signal, now, stage):
    if not exists(db):
        return None
    key = paper_scope(wallet), spec["campaign_id"]
    bar = signal["bar_end"]
    side = signal.get("side")
    price = (signal.get("reference_price") if spec.get("stockRoute", {}).get("source") == "bingx"
             else signal.get("bybit_reference_price"))
    receipt = signal.get("receipts", {}).get(side, {}).get("id")
    info = (
        dict(
            side=side,
            receipt=receipt,
            slots=spec.get("max_positions"),
            paperLeverage=(spec.get("paper_execution") or {}).get("leverage", 1),
            **shadow_terms(spec, price, bar),
        )
        if side and stage == "select"
        else None
    )
    extra = 0
    if stage == "reserve" and "gross" in policy(db, key):
        if not spec.get("fixed_quote_usdt") or spec.get("paper_execution"):
            p = policy(db, key)
            if p["mode"] == "paper":
                return "Health v%d · unknown projected exposure" % p["version"]
        else:
            extra = number(spec["fixed_quote_usdt"])
    with atomic(db):
        return admission(
            db,
            key,
            spec["strategy_id"],
            bar,
            now,
            stage=stage,
            signal=info,
            target=spec["symbol"],
            extra=extra,
        )


@lru_cache(maxsize=8)
def factory_rows(path, stamp):
    f = json.loads(path.read_text())
    return (
        f["campaign_id"],
        f.get("profile") or {},
        [
            r
            for r in f.get("approved", [])
            if r.get("outcome") == "PASS" and r.get("campaign_id") == f["campaign_id"]
        ],
    )


def destination_revision(account, limits):
    return digest([account["boundary"], json.loads(account["policy"] or "{}"), list(limits)])


def live_baseline(db, account, key, now, snap, cache):
    from .engine import active_orders
    from .allocation import _saved

    if (account["mode"] != "live" or snap.get("positions") != [] or snap.get("openOrders") != []
            or cache.get("divergent") or cache.get("unassigned") or cache.get("lots")
            or not account["reconciled"] or not 0 <= now - account["reconciled"] <= DEFAULT["maxAgeMs"]
            or active_orders(db, account["id"])):
        return
    terms = json.loads(account["policy"] or "{}")
    equity, budget = number(snap.get("equity")), number(terms.get("budgetUsdt"))
    limits = _saved(db, account)
    available = number(snap.get("available"))
    if equity and budget and available and limits:
        manual, dedicated = map(number, limits)
        initial = min(equity - manual, available - manual, budget, dedicated)
        if initial > 0:
            freeze_baseline(db, key, now, initial, terms.get("maxPositions"), destination_revision(account, limits))


def live_checkpoint(db, account, factory, now, *, observer=None):
    from .position_view import linked_positions
    from .catalog import plain_pair
    from .store import funding_gaps

    # An isolated observer can only read the execution ledger. All Health writes,
    # including cache refreshes and invalidations, belong to its own database.
    sink = db if observer is None else observer
    account = db.execute("SELECT * FROM accounts WHERE id=?", (account["id"],)).fetchone()
    if not account["campaign"] or not account["snapshot"]:
        return
    snap = json.loads(account["snapshot"])
    if not account["uid"] or snap.get("accountId") != account["uid"]:
        return
    path = Path(factory)
    stamp = path.stat().st_mtime_ns
    campaign, profile, approved = factory_rows(path, stamp)
    if campaign != account["campaign"] or not approved:
        if exists(sink):
            sink.execute(
                "UPDATE health_wallet SET body=json_set(body,'$.reconciled',null) WHERE scope=?",
                (live_scope(account),),
            )
        return
    key = live_scope(account), campaign
    positions = snap["positions"]
    sample = positions_sample(positions)
    # The Live wallet API does not prove the absence of deposits or withdrawals.
    counts = [
        db.execute("SELECT count(*) FROM " + table + " WHERE account=?", (account["id"],)).fetchone()[0]
        for table in ("fills", "funding", "orders")
    ]
    sample.update(
        equity=number(snap.get("equity")),
        flows=None,
        reconciled=account["reconciled"],
        cursor=digest(positions),
    )
    pending = funding_gaps(db, account["id"])
    cache = cached_history(
        sink, key, sample, [stamp, counts, sorted(pending), [(r["symbol"], r["side"], r["quantity"]) for r in positions]], now
    )
    if cache is not None and refresh(sink, key, now, sample):
        if observer is None:
            optional_baseline(live_baseline, db, account, key, now, snap, cache)
        return
    if cache is None:
        _, field = linked_positions(db, account["id"], positions, history_since=0)
        records = field["records"]
        cache = dict(
            divergent=field["divergent"],
            unassigned=counts[0] - len(field["events"]),
            lots=[r for r in records if not r["closedAt"]],
        )
        if field["divergent"] or any(r["closedAt"] and r.get("netPnl") is None for r in records):
            sample["stamp"] = None  # Recheck settlement coverage at the next reconciliation.
        sample["cache"] = cache
    else:
        marks = {(p["symbol"], p["side"]): p.get("markPrice") for p in positions}
        records = [dict(r, markPrice=marks.get((r["symbol"], r["side"]))) for r in cache["lots"]]
    sample["divergent"] = cache["divergent"]
    sample["unassigned"] = cache["unassigned"]
    rows = []
    for r in records:
        if r["origin"] != "monitor":
            continue
        # Fees are booked on entry too. Never treat an unknown partial realization as zero.
        partial = len(r["orderIds"]) > 1
        gross = r.get("realizedPnl", None if partial else 0)
        fee = number(r.get("fees"))
        booked = total([gross, -fee if fee is not None else None])
        if (
            not r["closedAt"]
            and (r["symbol"] in pending or db.execute(
                "SELECT 1 FROM funding WHERE account=? AND symbol=? AND time>=?",
                (account["id"], r["symbol"], r["openedAt"]),
            ).fetchone())
        ):
            booked = None
        rows.append(
            dict(
                id=r["entryId"],
                strategy=r["strategyId"],
                symbol=r["symbol"],
                campaign=r["campaignId"],
                closed=r["closedAt"],
                net=r.get("netPnl"),
                fee=fee,
                funding=r.get("funding"),
                booked=booked,
                open=marked(r["side"], r.get("markPrice"), r["entryPrice"], r["quantity"]),
            )
        )
    if account["venue"] == "bingx":

        def target(symbol):
            candidate = symbol[:-4] + "-USDT"
            return candidate if plain_pair(symbol, candidate) else symbol

        approved = [dict(s, destination=((s["stockRoute"].get("mapping") or {}).get("symbol")
                         if "stockRoute" in s else target(s["symbol"]))) for s in approved]
    result = checkpoint(sink, key, now, approved, profile, rows, sample)
    if observer is None:
        optional_baseline(live_baseline, db, account, key, now, snap, cache)
    return result


def live_guard(db, account, strategy, bar, now, stage, *, event=None, seq=None, target=None, extra=0):
    from .store import ExecutionError

    if not exists(db):
        return
    key = live_scope(account), account["campaign"]
    p = policy(db, key)
    try:
        reason = _guard(db, account, strategy, bar, now, stage, event, seq, target, extra)
    except Exception as exc:
        if p["mode"] == "observe":
            return
        raise ExecutionError("Health v%d · checkpoint unavailable" % p["version"], 409) from exc
    if reason:
        raise ExecutionError(reason, 409)


def _guard(db, account, strategy, bar, now, stage, event, seq, target, extra):
    key = live_scope(account), account["campaign"]
    info = None
    if event:
        info = dict(
            seq=seq,
            receipt=event["entry_receipt_id"],
            side=event["side"],
            price=event["bybit_reference_price"],
        )
        ref = db.execute(
            """SELECT r.body FROM health_reference r JOIN health_state s ON s.identity=r.id
                            WHERE s.scope=? AND s.campaign=? AND s.strategy=?""",
            (*key, strategy),
        ).fetchone()
        if ref:
            spec = json.loads(ref[0])["factory"]
            info.update(shadow_terms(spec, info["price"], bar))
            # Source marks never substitute for a destination fill.
            member = read(
                db,
                "SELECT body FROM health_state WHERE scope=? AND campaign=? AND strategy=?",
                (*key, strategy),
            )
            mark_shadow(db, key, member["symbol"], bar, info["price"])
    if extra and "gross" in policy(db, key):
        # Other entries in transit reserve notional too. An unpriced market
        # reservation cannot safely be treated as zero.
        for qty, price in db.execute(
            """SELECT qty,price FROM orders WHERE account=? AND purpose='entry'
                AND status NOT IN ('filled','cancelled','rejected')""",
            (account["id"],),
        ):
            if not price:
                if policy(db, key)["mode"] != "observe":
                    return "Health v%d · pending market exposure" % policy(db, key)["version"]
            else:
                extra += number(qty) * number(price)
    return admission(db, key, strategy, bar, now, stage=stage, signal=info, target=target, extra=extra)


def observe_effect(status, trades, receipts):
    """Fixed-fill diagnostic only. No assumption that a new order could replace a skipped one."""
    signals = {(s["strategy"], s["receipt"]): s for s in status["signals"] if not s["applied"]}
    matched = {}
    for t in trades:
        if (
            t["campaign"] != status["risk"]["campaign"]
            or t["origin"] != "monitor"
            or not receipts.get(t["id"])
        ):
            continue
        key = t["strategy"], digest(receipts[t["id"]])
        if key in signals and t["symbol"] == signals[key]["symbol"] and signals[key]["time"] <= t["opened"]:
            matched[key] = None if key in matched else t
    for key, t in matched.items():
        if not t:
            continue
        s = signals[key]
        if s["proposed"] and t["closed"]:
            s["observedNet"] = t["net"]
        # This difference includes basis when signal and fill venues differ.
        base, entry = number(s.get("sourcePrice")), number(t.get("entry"))
        if (
            base
            and base > 0
            and entry
            and entry > 0
            and t.get("side") in ("long", "short")
            and t["side"] == s.get("side")
        ):
            bps = float((entry / base - 1) * (10000 if t["side"] == "long" else -10000))
            s["entryGapBps"] = t["entryGapBps"] = bps
            s["fillDelay"] = t["opened"] - s["time"]


def outcomes(db, account, status, at):
    """Exact decision sequence plus receipt, never a symbol/time join."""
    from diagnostics.messages import public_reason

    items = {s["seq"]: s for s in status["signals"] if s.get("seq") is not None}
    if not items:
        return
    for seq, receipt, reason, spread in db.execute(
        """SELECT d.seq,d.receipt,d.reason,b.spread_bps
            FROM decisions d LEFT JOIN bingx_entry_spreads b ON b.account=d.account AND b.receipt=d.receipt
            AND b.at<=? AND b.attempt='signal:'||d.seq AND b.campaign=?
            WHERE d.account=? AND d.time<=? AND d.seq IN (SELECT value FROM json_each(?))""",
        (at, status["risk"]["campaign"], account, at, encode(list(items))),
    ):
        s = items[seq]
        if digest(receipt) == s["receipt"]:
            s["decision"] = public_reason(reason, "See execution ledger")
            s["spreadBps"] = float(spread) if spread is not None else None


def number_view(value):
    """Convert decimal text to display numbers only in named measure fields."""
    if isinstance(value, list):
        return [number_view(x) for x in value]
    if not isinstance(value, dict):
        return value
    fields = (
        "pf",
        "win",
        "dd",
        "maxDD",
        "peak",
        "net",
        "expectancy",
        "fees",
        "funding",
        "result",
        "realized",
        "open",
        "withoutBest",
        "gross",
        "dailyLoss",
        "walletDD",
        "walletLoss",
        "equity",
        "adjusted",
        "margin",
        "netExposure",
        "campaignResult",
        "netBeforeFunding",
        "sourcePrice",
    )
    return {k: float(v) if k in fields and isinstance(v, str) else number_view(v) for k, v in value.items()}


def report(db, scope, at, campaign=None):
    try:
        return number_view(projection(db, scope, at, campaign))
    except (TypeError, ValueError, ArithmeticError):
        return None
