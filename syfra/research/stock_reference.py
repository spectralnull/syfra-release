"""Dated class evidence, scoped to a native listing. Never a cross-venue conversion."""

from functools import lru_cache
import json
from pathlib import Path

from .stock_catalog import digest


def identity(row):
    # A relisting, rename or unit change needs new evidence, even for an unchanged ticker.
    return digest({k: row.get(k) for k in ("contractId", "symbol", "displayName", "launchTime", "size")})


@lru_cache(maxsize=1)
def _reference():
    return json.loads(Path(__file__).with_name("stock_reference.json").read_bytes())


def evidence(observation, supplied, events):
    if observation["exchange"] != "bingx" or observation["environment"] != "mainnet":
        return list(supplied), list(events)
    ref = _reference()
    at = observation["atMs"]
    if at < ref["observedAtMs"]:
        return list(supplied), list(events)
    result = list(supplied)
    actions = list(events)
    provided = {(e["exchange"], e["environment"], str(e["listingId"]), e["id"]) for e in events}
    explicit = {r["symbol"] for r in supplied if r["exchange"] == "bingx" and r["environment"] == "mainnet"}
    for row in observation["rows"]:
        symbol = row["symbol"]
        item = ref["instruments"].get(symbol)
        if not item or identity(row) != item["identity"]:
            continue
        for event in item.get("events", []):
            if ("bingx", "mainnet", str(row["contractId"]), event["id"]) not in provided:
                actions.append(dict(event, exchange="bingx", environment="mainnet", listingId=str(row["contractId"])))
        if symbol in explicit:
            continue
        # These factors preserve native price and API quantity. They make no claim about shares per lot.
        venue = item["market"]
        result.append(dict(exchange="bingx", environment="mainnet", symbol=symbol,
                           displayName=row["displayName"], listingId=str(row["contractId"]),
                           nativeSize=row["size"], launchTimeMs=row["launchTime"], kind=item["kind"],
                           underlyingTicker=item["ticker"], issuer=item["name"], referenceMarket=venue,
                           shareClass=item["ticker"], unitsPerContract="1", priceFactor="1",
                           underlyingId=f"native:bingx:mainnet:{row['contractId']}:{row['launchTime']}",
                           source=ref["sources"][item["directory"]]["url"] + "#" + item["identity"],
                           reviewedAtMs=ref["observedAtMs"], validFromMs=item["regularFromMs"]))
    return result, actions
