"""Private, read-only resolution of a destination distance request outside the MCP prompt."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from execution.allocation import require_allocation
from execution.catalog import plain_pair
from execution.store import account_binding, host_accounts, matches_registration, open_ledger
from execution.venues import build_venue
from execution.venue_http import bingx_account_reads
from . import roi_terms, backtest_leverage
from .replay_history import DISTANCE_SOURCE, ReplayBlocked, check_history, references, runtime
from .sizing_terms import equal_budget
from .targets import TargetIssue, resolve_target


def distance_only(policy):
    return any(item["source"].startswith(DISTANCE_SOURCE)
               for item in (policy or {}).get("history", {}).get("references", {}).values())


def pointer(policy):
    if not policy:
        return None
    if not distance_only(policy):
        return runtime().pointer(policy)
    sources = {item["source"] for item in policy["history"]["references"].values()}
    if len(sources) != 1:
        raise ValueError("Mixed leverage snapshots")
    match = re.fullmatch(re.escape(DISTANCE_SOURCE) + r"([a-f0-9]{32})/([a-f0-9]{64})", sources.pop())
    if not match:
        raise ValueError("Invalid distance reference")
    return dict(id=match[1], sha256=match[2])


def _distance_inputs(root, ref, profile, period):
    # load_snapshot verifies the original ID and SHA-256 before any projection.
    snapshot = runtime().load_snapshot(root, ref)
    if (not snapshot.get("replayGap")
            or (period is not None and snapshot["period"] != period)
            or profile.get("runId", snapshot["request"]) != snapshot["request"]
            or profile.get("backtestSizing") != "available_equity"
            or profile.get("preset") != snapshot["preset"]
            or profile.get(snapshot["exitField"]) != snapshot["exitChoice"]
            or profile["maxPositions"] != snapshot["slots"]
            or profile["entryWindowSeconds"] != snapshot["window"]
            or profile["oosDays"] != snapshot["days"]):
        raise ValueError("Distance profile changed")
    return snapshot, references(snapshot)


def frozen(root, profile, period=None):
    policy = profile.get("exitPolicy")
    ref = backtest_leverage.snapshot(profile)
    if ref:
        if not policy:
            return _distance_inputs(root, ref, profile, period)[0]
        if pointer(policy) != ref:
            raise ValueError("Divergent leverage and ROI snapshots")
    if not distance_only(policy):
        snapshot = runtime().frozen(root, profile, period)
        if snapshot and snapshot.get("replayGap"):
            raise ValueError("Destination replay scope changed")
        return snapshot
    snapshot, expected = _distance_inputs(root, pointer(policy), profile, period)
    if policy["history"] != dict(mode="destination_distance", references=expected):
        raise ValueError("Distance inputs changed")
    return snapshot


def compact(packet):
    profile = packet["profile"]
    rule = profile.get("exitPolicy")
    if not distance_only(rule):
        return runtime().compact(packet)
    # Never send the full map through the controller's 8 KiB channel or to MCP.
    return dict(packet, distanceReference=pointer(rule), profile=dict(profile, exitPolicy=dict(
        rule, history=dict(mode="destination_distance"))))


def expand_distance(root, packet):
    """Resolve a Syfra distance reference before native controller validation."""
    obj = dict(packet)
    ref = obj.pop("distanceReference")
    profile = obj["profile"]
    policy = profile["exitPolicy"]
    if (obj.get("paperEntries") is not False or "destinationReference" in obj
            # Restores have a new command ID. The original runId must still
            # match the snapshot request in frozen(), including after restart.
            or not profile.get("runId")
            or policy["history"] != {"mode": "destination_distance"}):
        raise ValueError("Invalid distance request")
    _, refs = _distance_inputs(root, ref, profile, obj["periodEnd"])
    history = dict(policy["history"], references=refs)
    obj["profile"] = dict(profile, exitPolicy=dict(policy, history=history))
    return obj


def automatic(messages):
    text = "\n".join(messages)
    return bool(re.search(r"\bdestination_distance\b|equivalencia com o destino|alavancagem de referencia", text)
                and not re.search(r"(?m)^\s*(exitpolicy|exitreferences)\s*=", text))


def replay_ready(manifest):
    return manifest.get("destinationReplay") == runtime().CAPABILITY and not manifest.get("destinationReplayIssues")


def readiness(manifest, *, require_replay=True):
    if manifest.get("campaignRunVersion") != 1 or manifest.get("positionSizingVersion") != 1:
        raise TargetIssue("blocked", "O controlador precisa vincular a pesquisa e o dimensionamento à conta selecionada.")
    if require_replay and not replay_ready(manifest):
        raise TargetIssue("blocked", "Atualize o controlador, Factory e Monitor para a mesma versão do replay de destino.")


def adapter(root, target, budget):
    live = Path(os.getenv("SYFRA_EXECUTION_DIR") or Path(root)/"live")
    config = host_accounts(live/"accounts.json")[target["accountId"]]
    with closing(open_ledger(live, read_only=True)) as db:
        account = db.execute("SELECT * FROM accounts WHERE id=?", (target["accountId"],)).fetchone()
        if (not account or not matches_registration(account, config) or config["venue"] != "bingx"
                or config["environment"] != target["environment"] or account_binding(account) != target["identity"]):
            raise ValueError("account changed")
        if require_allocation(db, account, "monitor") < budget:
            raise TargetIssue("blocked", "A margem dedicada ao Monitor é inferior ao orçamento solicitado.", target)
    return build_venue(config, allow_writes=False, catalog_root=live)


def check_identity(venue, target):
    identity = venue.reference_identity()
    if not identity or account_binding(dict(id=target["accountId"], venue="bingx", env=target["environment"],
                                            uid=identity)) != target.get("identity"):
        raise TargetIssue("blocked", "A identidade BingX difere da conta selecionada.", target)


@bingx_account_reads()
def read_settings(root, target, budget):
    venue = adapter(root, target, budget)
    check_identity(venue, target)
    catalog = venue.catalog_status()
    if (catalog["status"] != "ready" or catalog["environment"] != target["environment"]
            or not catalog["symbols"] or catalog.get("lastError")):
        raise TargetIssue("blocked", "Catálogo Bybit/BingX desatualizado ou incompleto.", target)
    contracts, errors = {}, {}
    # Serial pacing, no retry storm or order locks. A transport failure stops
    # the scan rather than continuing through hundreds of signed requests.
    for index, symbol in enumerate(sorted(catalog["symbols"])):
        if index:
            time.sleep(0.25)
        try:
            listing = venue.lookup_pair(symbol)
            native = listing["symbol"]
            if native != catalog["pairs"][symbol] or not plain_pair(symbol, native):
                raise ValueError("contract changed")
            current = venue.current_leverage(native)
            settings = {}
            for side in runtime().SIDES:
                lev = current.get(side)
                if isinstance(lev, (int, Decimal)) and not isinstance(lev, bool) and lev >= 1 and lev == int(lev):
                    settings[side] = int(lev)
                else:
                    errors[symbol + ":" + side] = "missing_current_leverage"
            contracts[symbol] = dict(symbol=native, version=listing["version"], sourceListing=listing["sourceListing"],
                                     observedMs=venue.clock(), leverage=settings)
        except Exception:
            errors[symbol] = "api_or_listing_unavailable"
            break
    check_identity(venue, target)
    latest = venue.catalog_status()
    if (latest["status"] != "ready" or latest["updatedAtMs"] != catalog["updatedAtMs"]
            or latest["pairs"] != catalog["pairs"]):
        errors["catalog"] = "catalog_changed"
    return dict(contracts=contracts, errors=errors, expected=len(catalog["symbols"]),
                excluded=sorted(catalog["excluded"]), catalogMs=catalog["updatedAtMs"])


def coverage(data):
    return " · ".join(f"{side.upper()} {sum(side in c['leverage'] for c in data['contracts'].values())}/{data['expected']}"
                      for side in runtime().SIDES)


def save(root, data):
    folder = runtime().directory(root)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = roi_terms.runtime().revision(data)
    path = folder/(digest + ".json")
    if not path.exists():
        temp = folder/(uuid4().hex + ".tmp")
        with temp.open("x", encoding="utf8") as out:
            json.dump(data, out, sort_keys=True, allow_nan=False)
        os.replace(temp, path)
    return dict(id=data["id"], sha256=digest)


def capture(root, row, messages, manifest):
    from .validation import position_slot_values
    readiness(manifest, require_replay=False)
    target = resolve_target(root, row)
    from .admission import check_destination, AdmissionNotice
    try:
        check_destination(target)
    except AdmissionNotice as exc:
        raise TargetIssue("blocked", str(exc), target) from None
    try:
        selected = json.loads(row["selected_target"] or "null") or {}
        if (target["venue"] != "bingx" or not target.get("identity") or target["identity"] != selected.get("identity")
                or target["accountId"] != selected["accountId"] or target["environment"] != selected["environment"]):
            raise ValueError("Target changed")
        budget = equal_budget(messages[0])
        values = position_slot_values(row["body"], json.loads(row["answers"]))
        if len(values) != 1:
            raise ValueError("No distinct position limit")
        count = values.pop()
        if not budget or not count or count != int(count) or budget != Decimal(target["marginPerSlotUsdt"])*count:
            raise ValueError("Inconsistent slots")
        spread = target["bingxEntrySpreadCapBps"]
    except (ValueError, KeyError, ArithmeticError, TypeError):
        raise TargetIssue("blocked", "Confirme a conta BingX, orçamento, vagas iguais, margem por posição e spread.", target) from None
    try:
        data = read_settings(root, target, budget)
    except TargetIssue:
        raise
    except Exception:
        record = save(root, dict(id=uuid4().hex, request=row["id"], errors={"account":"read_failed"}))
        raise TargetIssue("blocked", "Leitura BingX indisponível. Confira a API, conta, modo One-way e margem. "
                          f"Captura {record['sha256'][:12]}.", target) from None
    snap = dict(data, engine=runtime().CAPABILITY, id=uuid4().hex, request=row["id"], period=row["period_end"],
                account=target["accountId"], binding=target["identity"], environment=target["environment"],
                budget=str(budget), slots=int(count), perSlot=target["marginPerSlotUsdt"], spread=spread,
                entryMode=target.get("bingxEntryMode", "ioc"))
    if data["errors"] or len(data["contracts"]) != data["expected"]:
        record = save(root, snap)
        raise TargetIssue("blocked", f"Referências BingX indisponíveis · {coverage(data)} · "
                          f"{', '.join(list(data['errors'])[:4])} · captura {record['sha256'][:12]}.", target)
    return snap


def bind(root, snapshot, proposed, manifest, *, sizing_only=False):
    # Only a provider publishing all observations (including blocked trades)
    # can reproduce chronological competition between variants.
    producer = manifest["registeredStrategies"].get(proposed.get("preset"), {})
    tape = producer.get("executionTape") or {}
    choice = proposed.get(tape.get("exitField"))
    timers = tape.get("timers", {}).get(choice, [])
    if proposed.get("backtestSizing") != "available_equity":
        raise TargetIssue("blocked", "A captura de distância exige o patrimônio disponível no backtest.")
    days = proposed["oosDays"]
    limits = manifest["profileSchema"]["properties"]["oosDays"]
    if type(days) is not int or not limits["minimum"] <= days <= limits["maximum"]:
        raise ValueError("Informe o período OOS em dias inteiros dentro do limite do Factory.")
    data = dict(snapshot, days=days, window=proposed["entryWindowSeconds"],
                preset=proposed["preset"], predicate=tape.get("predicate"), timers=timers,
                exitField=tape.get("exitField"), exitChoice=choice)
    # Missing execution evidence affects the portfolio only. Freeze the
    # scope at preview so later file or worker changes cannot promote it.
    if sizing_only:
        data["replayGap"] = "Replay BingX pendente · captura apenas para dimensionamento do Factory."
    elif not replay_ready(manifest):
        data["replayGap"] = "Replay BingX pendente · versão indisponível no controlador ou Monitor."
    elif not timers or tape.get("clockMs") != 900000 or not tape.get("predicate") or proposed.get("exitMode"):
        data["replayGap"] = "Replay BingX pendente · o motor não publicou decisões e saídas compatíveis para o replay."
    elif data["entryMode"] not in ("ioc", "limit_ioc", "market"):
        data["replayGap"] = "Replay BingX pendente · a simulação exige entrada IOC ou Market."
    else:
        try:
            history = check_history(root, data)
            data["marketHash"] = roi_terms.runtime().revision(history)
        except ReplayBlocked as exc:
            data["replayGap"] = str(exc).splitlines()[0]
    ref = save(root, data)
    return ref if sizing_only else references(data)


def verify(root, profile, target, period, *, refresh=False):
    try:
        snapshot = frozen(root, profile, period)
        if not snapshot:
            return
        if (target.get("identity") != snapshot["binding"] or target["environment"] != snapshot["environment"]
                or target["accountId"] != snapshot["account"] or target["venue"] != "bingx"
                or not target.get("useVenueLeverage") or target["marginPerSlotUsdt"] != snapshot["perSlot"]
                or target["bingxEntrySpreadCapBps"] != snapshot["spread"]
                or target.get("bingxEntryMode", "ioc") != snapshot["entryMode"]
                or profile.get("backtestSizing") != "available_equity"):
            raise ValueError("binding")
        if not snapshot.get("replayGap"):
            check_history(root, snapshot, verify_files=refresh)
        if refresh:
            latest = read_settings(root, target, Decimal(snapshot["budget"]))
            if latest["errors"] or latest["contracts"].keys() != snapshot["contracts"].keys():
                raise ValueError("coverage")
            for symbol, expected in snapshot["contracts"].items():
                actual = latest["contracts"][symbol]
                for key in ("leverage", "symbol", "version", "sourceListing"):
                    if actual[key] != expected[key]:
                        raise TargetIssue("blocked", f"{symbol} divergiu da captura BingX. Revalide em uma nova prévia.", target)
        return snapshot
    except TargetIssue:
        raise
    except Exception:
        raise TargetIssue("blocked", "Não foi possível revalidar a conta, referências ou histórico BingX. "
                          "A pesquisa permanece bloqueada.", target) from None


def preview(profile, snapshot, manifest):
    start, end = runtime().interval(snapshot)
    def day(ms):
        return datetime.fromtimestamp(ms/1000, timezone.utc).date().isoformat()
    costs = manifest["inherited"]
    distances = []
    for name, rule in sorted(profile.get("exitPolicy", {}).get("variants", {}).items()):
        tp = rule["takeProfit"]
        if tp["enabled"]:
            levels = sorted({v for c in snapshot["contracts"].values() for v in c["leverage"].values()})
            distances.append(name.upper() + " · Factory e Live " + ", ".join(
                f"{l}× → {Decimal(str(tp['roiPct']))/l:.6g}%" for l in levels))
    n = len(snapshot["contracts"]) + len(snapshot["excluded"])
    timers = snapshot["timers"]
    labels = "/".join(f"T{t}" for t in timers)
    observed = [pair["observedMs"] for pair in snapshot["contracts"].values()]
    def stamp(at):
        return datetime.fromtimestamp(at/1000, timezone.utc).isoformat(timespec="seconds")
    return "\n".join([
        f"Bybit Linear USDT · {n} contratos no catálogo de execução"
        + (f" · {len(timers)*n} candidatos {labels} estimados" if timers else ""),
        f"UTC [{day(start)}, {day(end)}) · aquecimento desde {day(start-costs['warmupDays']*86400000)}",
        f"Factory · {profile['factoryCpuCores']} CPUs · {profile['initialCapitalUsdt']} USDT por teste · "
        f"{'1× · ' if 'backtestLeverage' not in profile else ''}patrimônio disponível · taxa {costs['feeBps']} bps · slippage {costs['slippageBps']} bps · funding Bybit",
        f"PF > {profile['minProfitFactorExclusive']} · DD {'<' if profile.get('drawdownComparison') == 'lt' else '≤'} "
        f"{profile['maxDrawdownPctInclusive']}% · mínimo {profile.get('minClosedTrades', 0)} operações",
        f"BingX {snapshot['environment']} · {snapshot['account']} · {coverage(snapshot)} · {len(snapshot['excluded'])} sem par",
        f"{snapshot['budget']} USDT solicitados · {snapshot['slots']} × {snapshot['perSlot']} USDT · "
        f"spread ≤ {snapshot['spread']} bps · {snapshot['window']} s · teto {costs['maxLeverage']}×",
        *distances, "Alavancagem atual por lado, aplicada retrospectivamente. Arredondamento por tick em cada mercado.",
        f"BingX · captura UTC {stamp(min(observed))} a {stamp(max(observed))} · entrada {snapshot['entryMode'].upper()}",
        f"Captura {snapshot['id']} · SHA-256 {roi_terms.runtime().revision(snapshot)}",
        (snapshot["replayGap"] + " A confirmação inicia a mineração na Bybit com a captura preservada. "
         "Equivalência de execução pendente. Sem autorização Live." if snapshot.get("replayGap") else
         "Replay BingX pendente até a seleção. Sem encaminhamento Live até validação e autorização independente.")
    ])
