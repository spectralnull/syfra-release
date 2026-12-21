"""Compatibility and immutable registration for the Databank and /pesquisa."""

import json
import re
import sqlite3
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from .alg_contract import DAY, PROTOCOL, digest, encode, immutable, members, options, source_path, verify
from .alg_market import public_capture, sha, instruments
from .alg_runtime import WORKER, link
from .journal import ResearchError
from .databank_factory import _step


def engines():
    import mm_engine.backtest.engine_v2 as native

    base = Path(__file__).resolve().parents[1]
    files = [
        base / "execution/alg_consolidation.py",
        base / "execution/strategy_health.py",
        base / "research/databank_native.py",
        base / "research/databank_factory.py",
        WORKER / "factory/alg_replay.py",
        WORKER / "monitor/alg_portfolio.py",
        WORKER / "monitor/market.py",
        WORKER / "whatif.py",
        Path(native.__file__),
        *Path(__file__).parent.glob("alg_*.py"),
    ]
    return dict(algomaker=version("mm-engine"), sources={p.name: sha(p) for p in sorted(files)})


def folder(root):
    return Path(root) / "research/alg"


def get_revision(root, ident):
    if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{64}", ident):
        raise ResearchError("Identificador da revisão inválido.")
    path = folder(root) / "revisions" / (ident + ".json")
    if not path.is_file():
        raise ResearchError("Revisão inexistente.", 404)
    obj = verify(json.loads(path.read_bytes()))
    if (
        obj["revision"] != ident
        or obj["engines"] != engines()
        or sha(source_path(root, obj["sha256"])) != obj["sha256"]
    ):
        raise ResearchError("Mudança de arquivo, motor ou revisão. Repita a verificação.", 409)
    return obj


def resolve(root, bank, rid):
    from .databank_native import read_package, verify_package, store, dispatch, identifier

    identifier(bank)
    identifier(rid)
    journal = Path(root) / "research/databank-import.sqlite3"
    if journal.exists():
        with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)) as db:
            for (d,) in db.execute(
                "SELECT digest FROM imports WHERE db=? AND bank=? AND record=? ORDER BY rowid DESC",
                (str(Path(store.DB_PATH).resolve()), bank, rid),
            ):
                path = source_path(root, d)
                if path.is_file():
                    source = path.read_bytes()
                    if sha(path) != d:
                        raise ResearchError("O SHA-256 da fonte diverge da importação.", 409)
                    package, _, _ = read_package(source.decode())
                    _, dest = verify_package(package, bank, rid)
                    return package, d, dest, "import"
    # Older banks require a licensed, open export. Never recover a hidden AST from internal tables.
    try:
        source = dispatch("export", root, dict(bankId=bank, recordId=rid))["content"]
        package, d, _ = read_package(source)
        _, dest = verify_package(package, bank, rid)
    except ResearchError as exc:
        raise ResearchError(f"{exc} Reimporte a fonte .alg aberta para vincular a revisão.", 422) from exc
    immutable(source_path(root, d), source.encode())
    return package, d, dest, "export"


def view(rev):
    rows = [
        {
            k: m[k]
            for k in (
                "index",
                "key",
                "name",
                "symbol",
                "interval",
                "origin",
                "issues",
                "id",
                "sourceId",
                "quantity",
                "costs",
                "execution",
                "estimate",
            )
        }
        for m in rev["members"]
    ]
    return {
        **{
            k: rev[k]
            for k in (
                "bankId",
                "recordId",
                "name",
                "revision",
                "sha256",
                "policy",
                "start",
                "end",
                "issues",
                "protocol",
            )
        },
        "members": rows,
        "engine": rev["engines"]["algomaker"],
        "history": "retrospective",
        "live": "requires-independent-approval",
    }


def prepare(root, bank, rid, raw):
    link()
    from factory.alg_replay import compile_member
    import whatif
    from monitor.alg_portfolio import quote
    from .alg_factory import wire
    import gzip

    package, d, dest, origin = resolve(root, bank, rid)
    root_rec = package["strategy"]
    pf = root_rec["strategy_def"].get("_portfolio") or {}
    all_members = list(members(package, dest))
    risk = all_members[0]["rules"].get("risk", {})
    cfg = all_members[0]["rules"].get("_run_cfg", {})
    ref = pf.get("capital") if pf else risk.get("sized_for_capital") or cfg.get("initial_equity")
    policy = options(raw, ref)
    if "whatIf" in policy:
        whatif.validate(policy["whatIf"])
    excluded = policy["exclude"]
    if set(excluded) - set(range(len(all_members))) or len(excluded) == len(all_members):
        raise ResearchError("A revisão deve preservar ao menos um membro e identificar todas as exclusões.")
    active = [m for m in all_members if m["index"] not in excluded]
    problems = []
    for field in ("exitPolicy", "shadowExitPolicy"):
        selectors = set(policy.get(field, {}).get("variants", {}))
        if selectors - {m["key"] for m in active}:
            raise ResearchError("Selecione membros da revisão ativa para a saída por ROI.")
    if pf.get("merge_type", "simulated") != "simulated":
        problems.append("Sem equivalência para o tipo de composição solicitado.")
    history = pf.get("janela") or cfg
    end = history.get("end") if policy.get("original") else raw.get("end")
    start = history.get("start") if policy.get("original") else raw.get("start")
    if policy.get("original") and (not start or not end):
        raise ResearchError("Janela original ausente. Selecione um intervalo UTC.")
    length = end - start if end else policy.get("days", 180) * DAY
    capture, data = public_capture(root, {m["symbol"] for m in active}, length, end)
    end = end or data["end"]
    start = start or end - length
    if end > data["end"]:
        problems.append("Fim posterior à captura.")
    terms = instruments(capture)
    prices = {}
    for m in all_members:
        sd = m["rules"]
        cfg = sd.get("_run_cfg") or {}
        risk = sd.get("risk") or {}
        m.update(
            quantity=risk.get(risk.get("sizing")),
            costs=cfg.get("costs") or {},
            execution=(sd.get("execution") or {}).get("mode"),
            issues=[],
            step=_step(m["interval"]),
            estimate=None,
        )
        if m["index"] in excluded:
            continue
        issues = m["issues"]
        m["origin"] = m["origin"] or policy.get("source")
        if m["origin"] != "bybit_api" or m["category"] != "linear" or not m["symbol"].endswith("USDT"):
            issues.append("Confirme uma origem linear USDT compatível com a captura.")
        if cfg.get("interval", m["interval"]) != m["interval"]:
            issues.append("Timeframe do setup divergente da origem.")
        if not m["step"] or m["step"] % 900000 or DAY % m["step"]:
            issues.append("Feed público não produz esse intervalo.")
        if not data["files"].get(m["symbol"]):
            issues.append("Histórico indisponível.")
        if m["ref"].get("weight", 1) != 1:
            issues.append("Peso sem equivalência para lotes absolutos.")
        if risk.get("sizing") == "fixed_lots" and risk.get("sized_for_capital") not in (
            None,
            policy["reference"],
        ):
            issues.append("Base de dimensionamento divergente.")
        if not cfg.get("initial_equity") or not m["costs"]:
            issues.append("Custos ou patrimônio do backtest não declarados.")
        if m["symbol"] not in terms:
            issues.append("Sem contrato linear USDT no catálogo de referência.")
        if risk.get("sizing") not in ("fixed_lots", "fixed_quote") and policy["sizing"] == "proportional":
            issues.append("Dimensionamento dinâmico exige base nativa proporcional homologada.")
        if not issues and risk.get("sizing") in ("fixed_lots", "fixed_quote"):
            try:
                symbol = m["symbol"]
                if symbol not in prices:
                    with gzip.open(capture / (symbol + ".json.gz")) as f:
                        points = [
                            (int(row[0]), row[4])
                            for page in json.load(f)["last"]
                            for row in page["response"]["result"]["list"]
                            if int(row[0]) + 900000 <= end
                        ]
                    prices[symbol] = max(points)
                stamp, price = prices[symbol]
                m["estimate"] = wire(
                    dict(price=price, at=stamp + 900000, **quote(risk, price, terms[symbol], policy))
                )
            except (KeyError, ValueError, ArithmeticError):
                issues.append("Prévia de lote ou série indisponível.")
        try:
            compile_member(m)
        except Exception as exc:
            issues.append(str(exc).splitlines()[0][:180])
    rev = dict(
        protocol=PROTOCOL,
        bankId=bank,
        recordId=rid,
        name=root_rec["name"],
        sha256=d,
        provenance=origin,
        exportedWith=package.get("engine_version"),
        members=all_members,
        policy=policy,
        engines=engines(),
        market=data,
        start=start,
        end=end,
        merge=pf.get("merge_type", "unit"),
        issues=problems,
    )
    rev["revision"] = digest(rev)
    immutable(folder(root) / "revisions" / (rev["revision"] + ".json"), encode(rev))
    immutable(folder(root) / "feeds" / rev["revision"], str(capture.resolve()).encode())
    return view(rev)


def command(root, data):
    from .alg_prompt import parse, lookup
    from .journal import valid_id
    from .alg_factory import offline
    import sys

    sys.addaudithook(offline)
    op = data["op"]
    if op == "resolve":
        text = data["text"]
        match = re.search(r"\brevis[aã]o\s*[:=]\s*([a-f0-9]{64})", text, re.I)
        if match:
            return view(get_revision(root, match[1].lower()))
        choices = lookup(text)
        policy = parse(text)
        if len(choices) != 1:
            return dict(choices=choices, policy=policy)
        return prepare(root, choices[0]["bankId"], choices[0]["recordId"], policy)
    if op == "preview":
        return prepare(root, data["bankId"], data["recordId"], data["policy"])
    if op == "revision":
        return view(get_revision(root, data["revision"]))
    if op == "live-review":
        rev = get_revision(root, data["revision"])
        run = data["run"]
        if not valid_id(run):
            raise ResearchError("Recibo inválido.")
        receipt = json.loads((folder(root) / "runs" / run / "receipt.json").read_bytes())
        if receipt["period"]["revision"] != rev["revision"] or receipt["status"] != "completed":
            raise ResearchError("Revisão sem aceite do Factory.")
        request = dict(
            run=run,
            revision=rev["revision"],
            policyHash=digest(rev["policy"]),
            authorization="none",
            status="pending",
            reason="Homologação independente de conta, instrumento e proteção necessária.",
        )
        immutable(folder(root) / "live-review" / (run + ".json"), encode(request))
        return request
    raise ResearchError("Ação de carteira desconhecida.")
