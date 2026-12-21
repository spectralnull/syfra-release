"""A single Bybit Paper campaign using two independently admitted views of one V5 traversal."""

from dataclasses import asdict
from functools import lru_cache

from . import stock_catalog as catalogs

MIXED = "crypto_and_stock_perpetuals"


def profile_class(selection):
    return MIXED if selection.get("marketClass") == "mixed" else selection["assetClass"]


def identity(member):
    return dict(listingId=member.symbol_id, launchTimeMs=member.launch_time_ms,
                revision=catalogs.digest(asdict(member)))


@lru_cache(maxsize=4)
def _snapshot(root, key, modified, size):
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    raw = catalogs.document(root, "observations", key)
    if not raw.get("bybitPages"):
        raise ValueError("O cadastro manual não contém as páginas V5. Renove-o com a mesma revisão de ações.")
    pages = raw["bybitPages"]
    if ((raw["exchange"], raw["environment"]) != ("bybit", "mainnet")
            or [r for p in pages for r in p["response"]["result"]["list"]] != raw["rows"]):
        raise ValueError("As duas classes exigem a mesma captura pública Bybit Linear.")
    return BybitUniverseSnapshot(raw["startedAtMs"], raw["atMs"], 1000,
                                 tuple(catalogs.wire(p).decode() for p in pages))


def snapshot(root, pin):
    # load() checks the pointer and the hash of the underlying observation before use.
    catalogs.load(root, "bybit", "mainnet", pin=pin)
    key = pin["observation"]
    try:
        stat = (catalogs.folder(root) / "observations" / (key + ".json")).stat()
        return _snapshot(root, key, stat.st_mtime_ns, stat.st_size)
    except (KeyError, TypeError, OSError) as exc:
        raise ValueError("Captura V5 incompleta. Renove o catálogo Bybit para combinar as duas classes.") from exc


def include_crypto(root, book):
    """Merge only the resolved membership. Sessions and destination mappings remain class specific."""
    crypto = snapshot(root, book["sourcePin"])
    requested = set(book["requested"])
    members = {m.symbol: identity(m) for m in crypto.members_at(book["asOfMs"], max_age_ms=catalogs.TTL)
               if not requested or m.symbol in requested}
    stocks = book["instruments"]
    if members.keys() & stocks.keys():
        raise ValueError("Identidade ambígua entre cripto e ações na Bybit.")
    if not members or not stocks:
        missing = "cripto" if not members else "ações individuais"
        raise ValueError(f"Seleção mista sem contratos elegíveis de {missing}. Confira a lista e o cadastro Bybit.")
    for symbol in members:
        book["exclusions"].pop(symbol, None)
    book.update(crypto=members, cryptoRevision=crypto.snapshot_id, marketClass="mixed",
                symbols=sorted(stocks.keys() | members.keys()))
    book["counts"].update(eligible=len(book["symbols"]), mapped=len(book["mappings"]) + len(members),
                          classified=book["counts"]["classified"] + len(crypto.members))
    return book


def campaign_catalog(root, selection, stocks):
    crypto = snapshot(root, selection["sourcePin"])
    if crypto.snapshot_id != selection["cryptoRevision"]:
        raise ValueError("O catálogo cripto diverge da prévia.")
    # Keep the original V5 pages for the worker's funding interval lookup.
    return dict(crypto.to_dict(), assetClass=MIXED, stocks=stocks)


def catalog_id(crypto, stocks):
    return catalogs.digest([MIXED, crypto, stocks])


class MixedSnapshot:
    """Use the native contract type and scoped book for each Bybit member."""

    def __init__(self, wire, reader):
        crypto = reader({k: v for k, v in wire.items() if k not in ("stocks", "assetClass")})
        stocks = reader(wire["stocks"])
        if (wire["stocks"]["assetClass"] != catalogs.ASSET
                or crypto.available_at_ms != stocks.available_at_ms
                or set(crypto.symbols).intersection(stocks.symbols)
                or catalogs.digest([r for p in wire["pages"] for r in p["response"]["result"]["list"]])
                != wire["stocks"]["rawHash"]):
            raise ValueError("Catálogos incompatíveis na campanha Bybit.")
        self.crypto, self.stocks = crypto, stocks
        self.snapshot_id = catalog_id(crypto.snapshot_id, stocks.snapshot_id)
        self.available_at_ms = crypto.available_at_ms
        self.members = crypto.members + stocks.members
        self.symbols = crypto.symbols + stocks.symbols

    def contract_at(self, symbol, **cut):
        return (self.stocks if symbol in self.stocks.symbols else self.crypto).contract_at(symbol, **cut)

    def activate(self, decision_at_ms, *, max_age_ms):
        from quantinsight.trade_flow import bybit_linear_books
        return bybit_linear_books(self.crypto.members_at(decision_at_ms, max_age_ms=max_age_ms)
                                  + self.stocks.members_at(decision_at_ms, max_age_ms=max_age_ms))


def matches_crypto(row, selection):
    symbol = row.get("symbol")
    member = selection.get("crypto", {}).get(symbol)
    return bool(member and "stockRoute" not in row and "stockCoverage" not in row
                and row.get("cryptoRevision") == selection["cryptoRevision"]
                and row.get("listing_version") == [member["listingId"], member["launchTimeMs"]])


def run_crypto(state, symbol, profile, folder):
    """Retain native crypto replay, fees, exits and WhatIf within the common campaign."""
    import campaign
    from .stock_worker import source_hash

    selection = profile["research_profile"]["stockUniverse"]
    contract = selection["crypto"][symbol]
    row = campaign.run_symbol(state, symbol, profile, folder)
    binding = dict(cryptoRevision=selection["cryptoRevision"], stockWorker=source_hash(),
                   listing_version=[contract["listingId"], contract["launchTimeMs"]])
    for item in (row, *row.get("strategies", ())):
        if item["symbol"] != symbol or "stockRoute" in item:
            raise ValueError("Contrato cripto divergente da campanha.")
        item.update(binding)
    return row


class MixedFeed:
    """Route reads by member. The Monitor still owns a single ranking, ledger and admission loop."""

    def __init__(self, crypto_feed, stock_feed, selection):
        self.crypto_feed, self.stock_feed, self.selection = crypto_feed, stock_feed, selection

    def __getattr__(self, name):
        return getattr(self.crypto_feed, name)

    def prepare(self, symbols, **options):
        requested = list(symbols)
        if not set(requested) <= set(self.selection["symbols"]):
            raise ValueError("Instrumento fora do catálogo misto.")
        self.crypto_feed.prepare((s for s in requested if s in self.selection["crypto"]), **options)
        self.stock_feed.prepare((s for s in requested if s in self.selection["instruments"]), **options)

    def warmup(self, specs):
        self.crypto_feed.warmup({k: v for k, v in specs.items() if k in self.selection["crypto"]})
        self.stock_feed.warmup({k: v for k, v in specs.items() if k in self.selection["instruments"]})

    def signals(self, spec):
        if spec["symbol"] in self.selection["instruments"]:
            return self.stock_feed.signals(spec)
        import market
        if not matches_crypto(spec, self.selection):
            raise ValueError("Contrato cripto fora da seleção confirmada.")
        catalog = self.crypto_feed.update_catalog()
        member = catalog.contract_at(spec["symbol"], decision_at_ms=market.milliseconds(), max_age_ms=market.DAY)
        if identity(member) != self.selection["crypto"][spec["symbol"]]:
            raise ValueError("A listagem cripto mudou desde a prévia.")
        return self.crypto_feed.signals(spec)
