"""Ground operator intent locally and bind the selected QI listings to a single account."""

from collections import defaultdict
from datetime import UTC, datetime
import re

from execution.venue_http import now_ms
from . import stock_catalog as catalogs
from .stock_catalog import ASSET, ASSETS, SOURCES, TRADFI, digest
from . import stock_mixed
from .targets import TargetIssue, fold

FIELD = "stockUniverse"
VERSION = "stock_perpetuals@1"
CATEGORIES = {"tradfi": "all", "commodity": "commodity", "commodities": "commodity",
              "indice": "index", "indices": "index", "forex": "forex", "cambio": "forex",
              "etf": "etf", "etfs": "etf"}
REQUEST = re.compile(
    r"\b(?:stock_perpetuals|stock perpetuals?|perpetuos? (?:lineares? )?(?:de |sobre )?acoes"
    r"(?: individuais| tokenizadas)?|acoes (?:individuais |tokenizadas )?(?:em )?perpetuos?"
    r"|(?P<wide>tradfi_perpetuals|tradfi perpetuals?|perpetuos? (?:lineares? )?(?:de |sobre )?"
    r"(?P<category>" + "|".join(CATEGORIES) + r"))|todos os perpetuos da bingx)\b")
SYMBOL = re.compile(r"\b[a-z0-9][a-z0-9.-]{0,62}usdt\b")
CRYPTO = r"(?:cripto(?:ativos?|moedas?|s)?|crypto)"
JOINT = r"\s*(?:\+|e(?: tambem)?|mais|,)\s*"
MIX = re.compile(r"\b(?:" + CRYPTO + JOINT + r"acoes|acoes(?: individuais| tokenizadas)?" + JOINT + CRYPTO + r")\b")
EXCLUDE = r"\b(?:sem|exceto|exclua|excluir|nao (?:quero|use|inclua))\s+"
VENUE = r"(bybit|bingx)"
SOURCE = re.compile(
    r"\b(?:fonte|origem|dados|sinais|historico|candles|pesquisa|mineracao)"
    r"(?: (?:do sinal|de dados|nativa?|nativos?|n[ao]|d[ao]|em|via|last|fechados?))* " + VENUE + r"\b"
    r"|\b" + VENUE + r" (?:como (?:a )?(?:fonte|origem)|nativa?)\b")
DEST = re.compile(r"\b(?:paper|destino|simulando|execucao|executar|live)"
                  r"(?: (?:em|na|a|pela|via|paper|live|simulando|corretora))* " + VENUE + r"\b")
ARROW = re.compile(r"\b" + VENUE + r"\s*(?:→|->)\s*" + VENUE + r"\b")


def intent(messages):
    text = "\n".join(fold(line) for line in messages)
    text = MIX.sub("cripto e perpetuos de acoes", text)
    match = REQUEST.search(text)
    if not match:
        return None
    categories = {CATEGORIES.get(m["category"], "all") if m["wide"] or m[0] == "todos os perpetuos da bingx"
                  else "stock" for m in REQUEST.finditer(text)}
    if len(categories) != 1:
        raise TargetIssue("clarification", "Escolha uma classe ou use Perpétuos TradFi para reuni-las.")
    wide = "stock" not in categories
    mixed = bool(re.search(r"\b" + CRYPTO + JOINT + r"(?:os )?perpetuos? (?:lineares? )?(?:de |sobre )?acoes\b", text))
    if (re.search(EXCLUDE + r"$", text[:match.start()])
            or re.search(r"\b(?:tambem|e) etfs?\b", text)
            or re.search(r"\b" + CRYPTO + r"\b", text) and (
                wide or not mixed or re.search(EXCLUDE + r"(?:(?:os |de )?perpetuos? de )?" + CRYPTO + r"\b", text))):
        raise TargetIssue("clarification", "Confirme as classes desejadas. Para combinar, use “Cripto e perpétuos de ações” em Paper Bybit.")
    sources = {a or b for a, b in SOURCE.findall(text)}
    destinations = set(DEST.findall(text))
    for source, destination in ARROW.findall(text):
        sources.add(source)
        destinations.add(destination)
    both = re.search(r"\b(?:duas fontes|ambas as fontes|(?:fontes?|dados da|sinais da) (?:bybit e (?:da )?bingx|bingx e (?:da )?bybit))\b", text)
    if both:
        sources.update(SOURCES)
    # A venue attached to a literal list describes the data, never the execution account.
    for clause in re.split(r"[.!?;\n]", text):
        if SYMBOL.search(clause) or REQUEST.search(clause):
            sources.update(re.findall(r"\b(?:da|na) (bybit|bingx)\b", DEST.sub("", clause)))
    if not sources and "bingx" in text and "bingx" not in destinations:
        raise TargetIssue("clarification", "Especifique se a BingX fornece os sinais ou os preços de execução.")
    if len(destinations) > 1 or (len(sources) > 1 and not both):
        raise TargetIssue("clarification", "Separe a fonte do sinal e o destino de execução.")
    symbols = sorted({s.upper() for s in SYMBOL.findall(text) if not s[:-4].isdigit()})
    if re.search(r"\b(?:lista|simbolos?)\b[^.\n]*\b[0-9]+usdt\b", text):
        raise TargetIssue("clarification", "Um código somente numérico em USDT é ambíguo na lista.")
    if not symbols and re.search(r"\b(?:lista (?:de |com )?|simbolos?\s*[:=]\s*)[a-z0-9]", text):
        raise TargetIssue("clarification", "Informe os símbolos nativos completos em USDT para a lista.")
    if symbols and re.search(r"\b(?:exceto|exclua|menos|excluir)\b[^.\n]*" + SYMBOL.pattern, text):
        raise TargetIssue("clarification", "Informe apenas a lista de inclusão ou escolha todos os elegíveis.")
    mode = "intersection" if "intersec" in text else "list" if symbols else "all"
    extra = dict(assetClass=TRADFI, marketClass=CATEGORIES.get(match["category"], "all")) if wide else {}
    if mixed:
        if (sources - {"bybit"} or destinations - {"bybit"} or "bingx" in text):
            raise TargetIssue("clarification", "Cripto e ações na mesma campanha exigem fonte Bybit e destino Paper Bybit.")
        extra["marketClass"] = "mixed"
    return [dict(source=src, filter=mode, symbols=symbols, destination=next(iter(destinations), None), **extra)
            for src in SOURCES if src in (sources or {"bybit"})]


def publish(manifest):
    """An optional extension. No injected defaults in old profiles or strategy hashes."""
    try:
        supported = all(callable(getattr(catalogs.engine(asset), name, None)) for asset in ASSETS for name in
                        ("select_universe", "build_catalog", "session_at", "coverage"))
    except ImportError:
        supported = False
    try:
        from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
        from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot
        from . import stock_bingx_worker
        bingx = supported and callable(PerpetualSnapshot.from_dict) and callable(stock_bingx_worker.validate) and all(
            callable(getattr(BingXNormalizedProvider, name, None)) for name in (
                "get_ohlcv", "get_mark_ohlcv", "get_funding_rate", "get_order_book"))
    except ImportError:
        bingx = False
    from .stock_worker import supports_bingx
    strategies = dict(manifest.get("registeredStrategies", {}))
    defaults = manifest.get("defaults", {})
    if defaults.get("preset"):
        strategies.setdefault(defaults["preset"], defaults)
    native = manifest.get("nativeComposition", {}).get("preset")
    manifest[FIELD] = dict(version=VERSION, assetClass=ASSET, catalog=supported,
        assetClasses=list(ASSETS), marketClasses=["all","stock","etf","commodity","index","forex","mixed"],
        filters=["all", "list", "intersection"], defaultSource="bybit", authorization="none",
        sources=dict(bybit=dict(factory=supported, price="LAST", timeframe="15m",
                               mixedPaper=stock_mixed.MIXED if supported else None),
                     bingx=dict(factory=bingx, price="LAST", timeframe="15m", venue="bingx_linear",
                                strategies=[k for k,v in strategies.items() if bingx and supports_bingx(k, v)],
                                reason=None if bingx else "O motor não carregou o adaptador USDT-M nativo da BingX.")),
        offlineReplay=dict(adapter="research.stock_native", sources=list(SOURCES),
                           strategies=[native] if supported and native in strategies else [],
                           requires=["LAST","MARK","funding","calendar","review"], campaign=False),
        destinations=dict(bybit=dict(paper="conditional", crossVenue="depth_replay", live="simulation_only"),
                          bingx=dict(paper="conditional", nativePaperLeverage=1, requiresSpreadLimit=True,
                                     crossVenue="depth_replay", live="simulation_only")),
        strategies={name: dict(timeframe="15m", basis="LAST", mode="continuous",
                               sessions=bool(meta.get("executionTape", {}).get("timers")))
                    for name, meta in strategies.items()
                    if manifest.get("presetDefaults", {}).get(name, meta).get("timeframe", "15m") == "15m"
                    and not name.startswith("omex.")})
    manifest["profileSchema"]["properties"][FIELD] = dict(type="object",
        description="Seleção local de perpétuos de ações ou TradFi. O host resolve instrumentos, sessões e destino.")
    kinds = manifest["profileSchema"]["properties"].get("symbolUniverse", {}).get("enum")
    if kinds is not None:
        kinds.extend(asset for asset in (*ASSETS, stock_mixed.MIXED) if asset not in kinds)
    venue = manifest["profileSchema"]["properties"].get("venue", {})
    if bingx and venue.get("const") == "bybit_linear":
        venue["enum"] = [venue.pop("const"), "bingx_linear"]
    elif bingx and "enum" in venue and "bingx_linear" not in venue["enum"]:
        venue["enum"].append("bingx_linear")
    return manifest


def _aliases(root, pin, source, requested):
    """Index actual listings by display name and reviewed ticker, never fabricate API symbols."""
    if source["exchange"] != "bingx" or not requested:
        return {}, {}
    raw = catalogs.document(root, "observations", pin["observation"])
    scheduled = {r["symbol"]: r["contractType"] for r in raw["schedules"]}
    names = defaultdict(set)
    for item in raw["rows"]:
        native = item["symbol"]
        if native not in scheduled:
            continue
        label = str(item.get("displayName") or "").upper().removesuffix("-USDT").strip()
        title, _, code = label.partition("(")
        tags = {title, code.rstrip(")")}
        listing = source["listings"].get(native)
        if listing and listing["reviewed"]:
            tags.add(listing["underlyingTicker"])
        if scheduled[native] == "nonCryptoCommodity":
            # User-facing commodity codes. Resolve only to the observed WTI or Brent product.
            tags.update({"OIL WTI": ("WTI", "CL"), "OIL BRENT": ("BRENT", "BZ")}.get(label, ()))
        for tag in tags:
            short = re.sub(r"[^A-Z0-9.]", "", tag)
            if short:
                names[short + "USDT"].add(native)
                names[short + "-USDT"].add(native)
    aliases, conflicts = {}, {}
    for literal in requested:
        if literal in source["listings"] or literal in source["excluded"]:
            continue
        matches = names.get(literal, set())
        if len(matches) == 1:
            aliases[literal] = next(iter(matches))
        elif matches:
            conflicts[literal] = "ambiguous_native_alias"
    return aliases, conflicts


def _selection(root, source, dest, pin, at, requested, category, intersection):
    aliases, conflicts = _aliases(root, pin, source, requested)
    symbols = [aliases.get(k, k) for k in requested if k not in conflicts] if requested else None
    selected = catalogs.engine(source["assetClass"]).select_universe(
        source, dest, at, symbols=symbols, intersection=intersection)
    selected["excluded"].update(conflicts)
    if category not in ("all", "mixed"):
        for symbol, item in list(selected["listings"].items()):
            if item.get("marketClass", "stock") != category:
                selected["excluded"][symbol] = "outside_market_class:" + item["marketClass"]
                for key in ("listings", "mappings", "unmapped"):
                    selected[key].pop(symbol, None)
    return selected, aliases


def resolve(root, choice, target, at):
    src = choice["source"]
    paper = target["venue"] == "paper"
    dst = choice.get("destination") or (src if paper else target["venue"])
    env = target.get("environment") or "mainnet"
    if not paper and dst != target["venue"]:
        raise ValueError("Corretora de destino divergente da conta selecionada.")
    asset = choice.get("assetClass", ASSET)
    category = choice.get("marketClass", "stock" if asset == ASSET else "all")
    if category == "mixed" and (not paper or env != "mainnet" or src != "bybit" or dst != src or asset != ASSET):
        raise ValueError("Cripto e ações na mesma campanha exigem fonte Bybit e destino Paper Bybit.")
    source, source_pin = catalogs.load(root, src, "mainnet", at=at, asset=asset)
    try:
        dest, dest_pin = catalogs.load(root, dst, env, at=at, asset=asset)
        warning = None
    except ValueError as exc:
        dest, dest_pin, warning = None, None, str(exc)
    requested = sorted(set(choice.get("symbols", [])))
    selected, aliases = _selection(root, source, dest, source_pin, at, requested, category,
                                   choice["filter"] == "intersection")
    instruments = selected["listings"]
    missing = dict(selected["unmapped"])
    if warning:
        missing.update(dict.fromkeys(instruments, warning))
    mappings = {k: v for k, v in selected["mappings"].items() if k in instruments}
    book = dict(schema=1, assetClass=asset, source=src, destination=dst, environment=env,
                accountId=target.get("accountId"), mode="paper" if paper else "live",
                filter=choice["filter"], requested=requested, symbols=sorted(instruments),
                sourceRevision=source["revision"], sourcePin=source_pin, destinationPin=dest_pin,
                instruments=instruments, mappings=mappings, exclusions=selected["excluded"], unmapped=missing,
                observedAtMs=source["observedAtMs"], asOfMs=at,
                counts=dict(listed=source["listedCount"], classified=source.get("tradfiCount", source["stockCount"]),
                            eligible=len(instruments), mapped=len(mappings), approved=None, executable=None),
                replayGap=warning or ("Profundidade, taxas e funding do destino pendentes."
                                      if src != dst else None))
    if aliases:
        book["aliases"] = aliases
    if asset == TRADFI:
        book.update(marketClass=category, classCounts=source["classCounts"])
    if category == "mixed":
        stock_mixed.include_crypto(root, book)
    return validate(dict(book, revision=digest(book)))


def validate(universe):
    try:
        data = dict(universe)
        signature = data.pop("revision")
        aliases = data.get("aliases", {})
        category = data.get("marketClass", "stock")
        crypto = data.get("crypto", {})
        if category == "mixed":
            if (not crypto or not data["instruments"] or crypto.keys() & data["instruments"].keys()
                    or not re.fullmatch("[a-f0-9]{64}", data["cryptoRevision"])
                    or (data["assetClass"], data["source"], data["destination"], data["mode"], data["environment"])
                    != (ASSET, "bybit", "bybit", "paper", "mainnet")
                    or data["sourcePin"] != data["destinationPin"]
                    or any(not isinstance(v, dict) or type(v.get("launchTimeMs")) is not int
                           or not re.fullmatch("[a-f0-9]{64}", v["revision"]) for v in crypto.values())):
                raise ValueError()
        elif "crypto" in data or "cryptoRevision" in data:
            raise ValueError()
        if (data["schema"] != 1 or data["assetClass"] not in ASSETS or signature != digest(data)
                or not aliases.keys() <= set(data["requested"])
                or (data["assetClass"] == ASSET and category not in ("stock", "mixed"))
                or (data["assetClass"] == TRADFI and data["marketClass"] not in {*CATEGORIES.values(), "stock"})
                or data["source"] not in SOURCES or data["destination"] not in SOURCES
                or data["filter"] not in ("all", "list", "intersection")
                or data["mode"] not in ("paper", "live") or data["sourceRevision"] != data["sourcePin"]["revision"]
                or data["symbols"] != sorted(data["instruments"].keys() | crypto.keys())
                or not data["mappings"].keys() <= data["instruments"].keys()
                or (data["filter"] == "list" and not data["requested"])
                or (data["requested"] and not set(data["symbols"]) <= {aliases.get(s, s) for s in data["requested"]})
                or (data["filter"] == "intersection" and data["mappings"].keys() != data["instruments"].keys())):
            raise ValueError()
        for sym, item in data["instruments"].items():
            pair = data["mappings"].get(sym)
            if (item["symbol"] != sym or item["exchange"] != data["source"] or item["environment"] != "mainnet"
                    or item["assetClass"] != data["assetClass"]
                    or category not in ("all", "mixed", item.get("marketClass", "stock"))
                    or not item["listingId"] or (pair is not None and (
                        pair["assetClass"] != data["assetClass"] or pair.get("marketClass") != item.get("marketClass") or
                        pair["exchange"] != data["destination"] or pair["environment"] != data["environment"]
                        or pair["underlyingId"] != item["underlyingId"]))):
                raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Universo de ações inválido ou divergente da revisão confirmada.") from exc
    return universe


def route(universe, symbol):
    return {**{k: universe[k] for k in ("assetClass", "revision", "source", "destination", "environment",
                                        "accountId", "mode")}, "instrument": universe["instruments"][symbol],
            "mapping": universe["mappings"].get(symbol), "unmapped": universe["unmapped"].get(symbol)}


def source_catalog(root, universe):
    return catalogs.load(root, universe["source"], "mainnet", pin=universe["sourcePin"], asset=universe["assetClass"])[0]


def same_listing(expected, actual):
    return (expected and actual and expected.get("marketClass") == actual.get("marketClass")
            and all(expected[key] == actual[key] for key in (
        "assetClass", "exchange", "environment", "product", "symbol", "listingId", "launchTimeMs", "underlyingTicker",
        "underlyingId", "issuer", "shareClass", "simulated",
        "referenceMarket", "unitsPerContract", "priceFactor", "validFromMs", "validUntilMs")))


def compatible_revision(expected, observed):
    """A changing BingX notional floor alone does not create a different signal book."""
    if not same_listing(expected, observed):
        return False
    if expected["revision"] == observed["revision"]:
        return True
    if expected["exchange"] != "bingx" or expected["minQty"] == observed["minQty"]:
        return False
    # Compare every immutable field. The current observation controls permissions and sessions.
    mutable = {"minQty", "revision", "observedAtMs", "availableAtMs", "session", "calendar",
               "canOpen", "canClose", "apiStateOpen", "apiStateClose", "tradingStatus"}
    return all(expected.get(k) == observed.get(k) for k in (expected.keys() | observed.keys()) - mutable)


def current_source(root, record, at):
    current = catalogs.load(root, record["source"], "mainnet", at=at, asset=record["assetClass"])[0]
    item = record["instrument"]
    observed = current["listings"].get(item["symbol"])
    if not compatible_revision(item, observed):
        raise ValueError("Identidade ou escala da origem alterada. Refaça a seleção.")
    return current


def revalidate(root, record, at):
    source = current_source(root, record, at)
    symbol = record["instrument"]["symbol"]
    destination = catalogs.load(root, record["destination"], record["environment"], at=at, asset=record["assetClass"])[0]
    result = catalogs.engine(record["assetClass"]).select_universe(source, destination, at, symbols=[symbol])
    mapping = result["mappings"].get(symbol)
    if not compatible_revision(record.get("mapping"), mapping):
        raise ValueError(result["unmapped"].get(symbol, "Identidade ou escala do destino alterada."))
    return result["listings"][symbol], mapping


def verify(root, universe, target, at):
    validate(universe)
    if (target["venue"] != "paper" or universe["mode"] != "paper" or
            target["accountId"] != universe["accountId"] or universe["environment"] != "mainnet"):
        raise ValueError("A conta ou a fonte diverge do contrato Paper do worker.")
    if not universe["symbols"]:
        raise ValueError("Nenhuma listagem elegível na revisão de pesquisa.")
    asset = universe["assetClass"]
    pinned = source_catalog(root, universe)
    pinned_destination = (catalogs.load(root, universe["destination"], universe["environment"],
                                        pin=universe["destinationPin"], asset=asset)[0] if universe["destinationPin"] else None)
    original, aliases = _selection(root, pinned, pinned_destination, universe["sourcePin"], universe["asOfMs"],
                                   universe["requested"], universe.get("marketClass", "stock"),
                                   universe["filter"] == "intersection")
    counts = universe["counts"]
    extra = 0
    classified = pinned.get("tradfiCount", pinned["stockCount"])
    if "crypto" in universe:
        expected = stock_mixed.include_crypto(root, dict(universe, counts=dict(classified=classified),
            instruments=original["listings"], mappings=original["mappings"], exclusions=original["excluded"]))
        if expected["crypto"] != universe["crypto"] or expected["cryptoRevision"] != universe["cryptoRevision"]:
            raise ValueError("A seleção cripto diverge do catálogo da prévia.")
        extra = len(expected["crypto"])
        classified = expected["counts"]["classified"]
    if (counts["eligible"] != len(original["listings"]) + extra or counts["mapped"] != len(original["mappings"]) + extra
            or counts["listed"] != pinned["listedCount"]
            or counts["classified"] != classified
            or universe.get("classCounts") != pinned.get("classCounts")
            or original["listings"] != universe["instruments"] or original["mappings"] != universe["mappings"]
            or original["excluded"] != universe["exclusions"] or aliases != universe.get("aliases", {})):
        raise ValueError("O perfil diverge das listagens observadas na prévia.")
    current, current_pin = catalogs.load(root, universe["source"], "mainnet", at=at, asset=asset)
    if extra:
        crypto = stock_mixed.snapshot(root, current_pin)
        for symbol, expected in universe["crypto"].items():
            member = crypto.contract_at(symbol, decision_at_ms=at, max_age_ms=catalogs.TTL)
            if expected != stock_mixed.identity(member):
                raise ValueError(f"{symbol} mudou na origem. Refaça a prévia.")
    for symbol, instrument in universe["instruments"].items():
        observed = current["listings"].get(symbol)
        if not compatible_revision(instrument, observed):
            raise ValueError(f"{symbol} mudou na origem. Refaça a prévia.")
    # A missing execution book does not invalidate independent source research.
    if universe["filter"] == "intersection":
        dest = catalogs.load(root, universe["destination"], universe["environment"], at=at, asset=asset)[0]
        now = catalogs.engine(asset).select_universe(current, dest, at, symbols=universe["symbols"], intersection=True)
        if any(not compatible_revision(pair, now["mappings"].get(sym)) for sym, pair in universe["mappings"].items()):
            raise ValueError("A interseção de listagens mudou desde a prévia.")


def compact(root, packet):
    profile = packet["profile"]
    key = catalogs.save_document(root, "selections", validate(profile[FIELD]))
    return dict(packet, profile=dict(profile, stockUniverse={"sha256": key}))


def expand(root, packet):
    value = packet["profile"][FIELD]
    if not isinstance(value, dict) or set(value) != {"sha256"}:
        raise ValueError("A seleção deve apontar para o recibo local.")
    selected = catalogs.document(root, "selections", value["sha256"])
    if packet.get("paperEntries") is False:
        raise ValueError("A rota Live requer contrato de admissão próprio.")
    verify(root, selected, {"venue": "paper", "accountId": packet.get("paperWalletId")}, now_ms())
    return dict(packet, profile=dict(packet["profile"], stockUniverse=selected))


def preview(u, days=None):
    name = {"bybit": "Bybit", "bingx": "BingX"}
    c = u["counts"]
    simulated = any(i["simulated"] for i in u["instruments"].values())
    label = "Perpétuos de ações" if u["assetClass"] == ASSET else "Perpétuos TradFi"
    if "crypto" in u:
        label = "Cripto + perpétuos de ações"
    lines = [f"{label} · {name[u['source']]} LAST → {u['mode'].title()} {name[u['destination']]} "
             f"· {u['environment']} · {u['revision'][:12]}",
             f"{c['listed']} listados · {c['classified']} classificados · {c['eligible']} selecionados · "
             f"{c['mapped']} correspondências. "
             "Aprovação e execução pendentes."]
    if "crypto" in u:
        lines.append(f"{len(u['crypto'])} contratos cripto e {len(u['instruments'])} ações individuais. "
                     "Uma campanha, uma carteira Paper e um limite compartilhado de posições.")
        lines.append("Cripto · " + ", ".join(list(u["crypto"])[:12]))
    if u.get("classCounts"):
        labels = {"stock":"ações", "stock_unclassified":"tipo pendente", "etf":"ETFs", "commodity":"commodities",
                  "index":"índices", "forex":"câmbio"}
        lines.append("Cadastro · " + ", ".join(f"{n} {labels[k]}" for k,n in u["classCounts"].items()))
    if u.get("aliases"):
        lines.append("Símbolos · " + ", ".join(f"{k} → {v}" for k,v in list(u["aliases"].items())[:12]))
    if simulated:
        lines.append("Amostra offline com revisões e equivalências simuladas. Sem homologação operacional.")
    for symbol in sorted(u["instruments"])[:12]:
        a, b = u["instruments"][symbol], u["mappings"].get(symbol)
        dest = f"{b['symbol']} #{b['listingId']}" if b else u["unmapped"].get(symbol, "sem equivalência")
        start = datetime.fromtimestamp(a["regularFromMs"]/1000, UTC).isoformat()
        lines.append(f"{symbol} #{a['listingId']} · {a['issuer']} · {a['session']['state']} · "
                     f"período regular desde {start} → {dest}")
    if u["source"] == "bingx" and u["destination"] == "bingx":
        lines.append("Paper BingX exige 1×, limite de spread e profundidade observada. Limites privados sem homologação.")
    if days:
        lines.append(f"Cobertura solicitada de {days} dias. Barras, aquecimento e lacunas dependem do histórico regular.")
        if "crypto" in u:
            start = (u["asOfMs"] // 86_400_000 - days) * 86_400_000
            short = sum(i["regularFromMs"] > start for i in u["instruments"].values())
            if short:
                lines.append(f"{short} de {len(u['instruments'])} ações sem período regular comprovado para toda "
                             "a janela. O Factory registra a cobertura de cada contrato e continua a pesquisa.")
    if u["exclusions"]:
        lines.append("Exclusões · " + ", ".join(f"{k} ({v})" for k,v in list(u["exclusions"].items())[:8]))
    if u["replayGap"]:
        lines.append(u["replayGap"] + " O resultado da origem permanece separado.")
    return "\n".join(lines)
