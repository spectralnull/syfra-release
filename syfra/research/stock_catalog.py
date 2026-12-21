"""Public instruments only. Capture and selection never call an authenticated endpoint."""

import argparse
import fcntl
import hashlib
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlencode

from execution.venue_http import HOSTS, now_ms, request, rows, unwrap
from .account_runtime import base_root
from .alg_runtime import link_quantinsight, quantinsight_root

ASSET = "stock_perpetuals"
TRADFI = "tradfi_perpetuals"
ASSETS = (ASSET, TRADFI)
TTL = 7_200_000
SOURCES = ("bybit", "bingx")


def engine(asset=ASSET):
    link_quantinsight()
    if asset == ASSET:
        from quantinsight.market_data import stock_perpetuals as module
    elif asset == TRADFI:
        from quantinsight.market_data import tradfi_perpetuals as module
    else:
        raise ValueError("Classe de perpétuos desconhecida.")
    if not Path(module.__file__).resolve().is_relative_to(quantinsight_root() / "src"):
        raise ImportError("O catálogo carregado diverge do QuantInsight selecionado.")
    return module


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=str).encode()


def digest(value):
    return hashlib.sha256(wire(value)).hexdigest()


def folder(root):
    return base_root(root) / "catalogs" / ASSET / "v1"


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def save_document(root, section, data):
    content = wire(data)
    key = hashlib.sha256(content).hexdigest()
    path = folder(root) / section / (key + ".json")
    if not path.exists():
        _atomic(path, content)
    elif path.read_bytes() != content:
        raise ValueError("O arquivo de evidência diverge de seu SHA-256.")
    return key


def document(root, section, key):
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("Referência do catálogo inválida.")
    content = (folder(root) / section / (key + ".json")).read_bytes()
    if hashlib.sha256(content).hexdigest() != key:
        raise ValueError("Conteúdo da revisão do catálogo alterado.")
    return json.loads(content)


def capture(exchange, environment="mainnet", *, transport=request, clock=now_ms):
    """Complete independent traversals, including closed contracts. No shared crypto cache."""
    if (exchange, environment) not in HOSTS:
        raise ValueError("Origem ou ambiente de instrumentos inválido.")
    host = HOSTS[exchange, environment]
    started = clock()

    def get(path):
        return unwrap(transport("GET", host, path, {}, None), exchange)

    instruments, schedules, pages = [], [], []
    if exchange == "bybit":
        cursor, seen = "", set()
        while True:
            uri = "/v5/market/instruments-info?" + urlencode({
                "category": "linear", "limit": 1000, **({"cursor": cursor} if cursor else {})})
            reply = transport("GET", host, uri, {}, None)
            pages.append(dict(request_cursor=cursor, received_at_ms=clock(), response=reply))
            page = unwrap(reply, exchange)
            batch = rows(page.get("list"))
            cursor = page.get("nextPageCursor")
            if (page.get("category") != "linear" or not isinstance(cursor, str)
                    or unquote(cursor) in seen or not batch or len(batch) > 1000):
                raise ValueError("Travessia incompleta do catálogo Bybit Linear.")
            instruments.extend(batch)
            if not cursor:
                break
            seen.add(unquote(cursor))
    else:
        instruments = rows(get("/openApi/swap/v2/quote/contracts"))
        schedules = rows(get("/openApi/swap/v1/quote/tradingSchedule"))
    at = clock()
    if not instruments or not 0 <= at - started <= TTL or exchange == "bingx" and not schedules:
        raise ValueError("Cadastro de instrumentos vazio ou vencido.")
    observation = dict(exchange=exchange, environment=environment, rows=instruments, schedules=schedules, atMs=at)
    if pages:
        # Crypto admission must be able to replay the complete exchange traversal, including clocks.
        observation.update(bybitPages=pages, startedAtMs=started)
    return observation


def _build(observation, asset=ASSET):
    return engine(asset).build_catalog(observation["exchange"], observation["rows"], observation["reviews"],
                                  observation["atMs"], environment=observation["environment"],
                                  schedules=observation["schedules"], events=observation["events"])


def _pointer(root, exchange, environment):
    if (exchange, environment) not in HOSTS:
        raise ValueError("Origem ou ambiente de instrumentos inválido.")
    return folder(root) / f"{exchange}-{environment}.json"


def _prior_sessions(raw, prior):
    """Keep only the elapsed portion that fell off the exchange's rolling schedule."""
    from .stock_reference import identity
    if (prior["exchange"], prior["environment"]) != (raw["exchange"], raw["environment"]):
        raise ValueError("O histórico pertence a outra origem.")
    old = _build(prior, TRADFI)["listings"]
    identities = {row["symbol"]: identity(row) for row in prior["rows"]}
    unchanged = {r["symbol"] for r in raw["rows"] if identities.get(r["symbol"]) == identity(r)}
    for schedule in raw["schedules"]:
        symbol = schedule["symbol"]
        if symbol not in unchanged or symbol not in old or not schedule.get("sessions"):
            continue
        previous = old[symbol]["calendar"]
        limit = min(raw["atMs"], min(int(w["startTime"]) for w in schedule["sessions"]))
        archived = []
        for w in previous["windows"]:
            start, end = w["startMs"], min(w["endMs"], limit)
            if start >= end:
                continue
            if archived and start < archived[-1]["endTime"]:
                # Overlapping exceptional windows must be reconciled before reuse.
                archived = []
                break
            if (previous["marketStatus"] != "open" and w["state"] == "open"
                    and start <= prior["atMs"] < end):
                continue
            item = dict(startTime=start, endTime=end, type=w["type"], publishedAtMs=w["publishedAtMs"])
            if (archived and archived[-1]["endTime"] == start and archived[-1]["type"] == item["type"]
                    and archived[-1]["publishedAtMs"] == item["publishedAtMs"]):
                archived[-1]["endTime"] = end
            else:
                archived.append(item)
        if archived:
            schedule["archivedSessions"] = archived


def _regular_observations(raw, prior):
    """Carry forward the first observed regular listing, never its unverified launch history."""
    if raw["reviews"] or raw["events"]:
        return
    before = _build(prior)["listings"] if prior else {}
    for symbol, listing in _build(raw)["listings"].items():
        previous = before.get(symbol)
        event = None
        if previous and all(listing[k] == previous[k] for k in (
                "listingId", "launchTimeMs", "underlyingTicker", "issuer", "referenceMarket",
                "unitsPerContract", "priceFactor", "tickSize", "qtyStep")):
            event = next((e for e in previous["events"] if e["id"] == "bybit-first-regular-observation"), None)
        raw["events"].append(event or dict(
            id="bybit-first-regular-observation", kind="regular", exchange="bybit", environment=raw["environment"],
            listingId=listing["listingId"], publishedAtMs=raw["atMs"], effectiveAtMs=raw["atMs"],
            source="https://api.bybit.com/v5/market/instruments-info?category=linear#" + listing["listingId"]))


def publish(root, observation, *, reviews=(), events=(), asset=ASSET, automatic=False):
    """Pin the observed wire data separately from the operator's dated identity evidence."""
    from .stock_reference import evidence
    path = _pointer(root, observation["exchange"], observation["environment"])
    reviews, events = evidence(observation, reviews, events)
    raw = json.loads(wire(dict(observation, reviews=reviews, events=events)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = json.loads(path.read_bytes()) if path.exists() else None
        if automatic and prior and not prior.get("automatic"):
            raise ValueError("Cadastro manual preservado durante a renovação.")
        if automatic and raw["exchange"] == "bybit":
            _regular_observations(raw, document(root, "observations", prior["observation"]) if prior else None)
        if prior and raw["exchange"] == "bingx" and raw["atMs"] >= prior["atMs"]:
            _prior_sessions(raw, document(root, "observations", prior["observation"]))
        catalog = _build(raw)
        result = catalog if asset == ASSET else _build(raw, asset)
        pointer = dict(observation=digest(raw), revision=catalog["revision"], atMs=raw["atMs"])
        if automatic:
            pointer["automatic"] = True
        if prior and pointer != prior and pointer["atMs"] <= prior["atMs"]:
            raise ValueError("Captura anterior ou conflitante. A revisão corrente foi preservada.")
        save_document(root, "observations", raw)
        _atomic(path, wire(pointer))
    return result


def refresh_native(root, at, *, exchange="bingx", bootstrap=False):
    """Only refresh public catalogs owned by an explicit native Paper request."""
    path = _pointer(root, exchange, "mainnet")

    def due():
        if not path.exists():
            return bootstrap
        pointer = json.loads(path.read_bytes())
        return pointer.get("automatic") is True and at - pointer["atMs"] >= TTL - 900_000

    if not due():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".refresh.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if not due():
            return
        lock.seek(0)
        previous = lock.read()
        if previous.isdigit() and 0 <= at - int(previous) < 60_000:
            return
        lock.seek(0)
        lock.truncate()
        lock.write(str(at))
        lock.flush()
        try:
            current = capture(exchange)
            publish(root, current, asset=TRADFI if exchange == "bingx" else ASSET, automatic=True)
        except (ValueError, OSError, KeyError, TypeError, ImportError) as exc:
            venue = "BingX" if exchange == "bingx" else "Bybit"
            raise ValueError(f"Falhou a atualização pública da {venue}. A última revisão foi preservada.") from exc


def import_sample(root, sample, *, sources=SOURCES):
    """Replay an offline exchange fixture without resetting its observation clock."""
    return {name: publish(root, dict(exchange=name, environment="mainnet", rows=sample[name],
                                     schedules=sample.get("schedules", []) if name == "bingx" else [],
                                     atMs=sample["atMs"]), reviews=sample.get("reviews", []),
                          events=sample.get("events", [])) for name in sources}


@lru_cache(maxsize=8)
def _compiled(root, key, modified, size, asset):
    # Verify the archive before compiling, cache only that immutable revision in this process.
    return _build(document(root, "observations", key), asset)


def load(root, exchange, environment, *, at=None, pin=None, asset=ASSET):
    pointer = _pointer(root, exchange, environment)
    try:
        ref = pin if pin is not None else json.loads(pointer.read_bytes())
        if at is not None and not 0 <= at - ref["atMs"] <= TTL:
            raise ValueError(f"Catálogo {exchange} {environment} vencido ou ainda indisponível.")
        key = ref["observation"]
        if not re.fullmatch("[a-f0-9]{64}", key):
            raise ValueError("Revisão de instrumentos inválida.")
        stat = (folder(root) / "observations" / (key + ".json")).stat()
        args = root, key, stat.st_mtime_ns, stat.st_size
        catalog = _compiled(*args, asset)
        if pin is None and asset == TRADFI:
            # Both projections consume the same verified observation. Preserve existing v1 pins.
            if _compiled(*args, ASSET)["revision"] != ref["revision"]:
                raise ValueError("A revisão base dos instrumentos mudou.")
            ref = dict(ref, revision=catalog["revision"], assetClass=asset)
        if ref.get("assetClass", ASSET) != asset:
            raise ValueError("A revisão pertence a outra classe de instrumentos.")
        if (catalog["revision"] != ref["revision"] or catalog["exchange"] != exchange
                or catalog["environment"] != environment or catalog["observedAtMs"] != ref["atMs"]):
            raise ValueError("A revisão dos instrumentos mudou.")
        return catalog, ref
    except (KeyError, OSError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Catálogo {exchange} {environment} ausente ou incompleto. Atualize os dados públicos.") from exc


def main():
    parser = argparse.ArgumentParser(description="Atualizar cadastros públicos de perpétuos de ações e TradFi.")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--venue", choices=SOURCES, required=True)
    parser.add_argument("--environment", default="mainnet")
    parser.add_argument("--asset-class", choices=ASSETS, default=ASSET)
    parser.add_argument("--evidence", type=Path, help="JSON local com reviews e events datados")
    args = parser.parse_args()
    evidence = json.loads(args.evidence.read_bytes()) if args.evidence else {}
    if any(r.get("simulated") for r in evidence.get("reviews", [])):
        parser.error("Uma revisão simulada é exclusiva dos testes offline.")
    observation = capture(args.venue, args.environment)
    result = publish(args.state_dir, observation, reviews=evidence.get("reviews", []),
                     events=evidence.get("events", []), asset=args.asset_class)
    print(json.dumps({k: result[k] for k in ("assetClass", "exchange", "revision", "observedAtMs", "listedCount", "stockCount",
                                                "tradfiCount", "classCounts") if k in result}
                     | {"eligible": len(result["listings"]), "authorization": "none"}))


if __name__ == "__main__":
    main()
