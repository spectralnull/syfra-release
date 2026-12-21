"""Data-only, ordered .alg revisions. No code from an export enters the evaluator."""

import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path

from .journal import ResearchError

DAY = 86_400_000
PROTOCOL = "alg.portfolio@1"
RULES = ("entry", "entry_long", "entry_short", "exit", "exit_long", "exit_short")
MAX_MEMBERS = 512


def encode(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("chave duplicada")
    return obj


def check_tree(value, depth=0):
    if depth > 48:
        raise ResearchError("Estrutura .alg muito profunda.")
    if isinstance(value, dict):
        for key, child in value.items():
            if key.casefold() in {
                "api_key",
                "apikey",
                "api_secret",
                "secret",
                "credentials",
                "password",
                "authorization",
                "permissions",
                "accountid",
                "access_token",
                "private_key",
            }:
                raise ResearchError("Credenciais e autorizações não pertencem ao arquivo .alg.")
            check_tree(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            check_tree(child, depth + 1)
    elif type(value) in (int, float) and (not math.isfinite(value) or abs(value) > 2**53 - 1):
        raise ResearchError("Número fora da precisão suportada no .alg.")


def validate_export(package):
    check_tree(package)
    if type(package.get("format_version")) is not int or package["format_version"] != 1:
        raise ResearchError("Versão do formato .alg incompatível.")
    root = package["strategy"]
    pf = root["strategy_def"].get("_portfolio")
    if "is_portfolio" in package and package["is_portfolio"] is not (pf is not None):
        raise ResearchError("Tipo declarado diverge da composição.")
    if pf is not None:
        if (
            not isinstance(pf, dict)
            or not isinstance(pf.get("members"), list)
            or not isinstance(pf.get("member_defs"), list)
        ):
            raise ResearchError("Carteira .alg sem composição válida.")
        if not 1 <= len(pf["members"]) <= MAX_MEMBERS or len(pf["member_defs"]) > MAX_MEMBERS:
            raise ResearchError("Quantidade inválida de membros da carteira .alg.")
        if pf.get("n_members", len(pf["members"])) != len(pf["members"]):
            raise ResearchError("Contagem de membros divergente.")
    for rec in pf["member_defs"] if pf is not None else [root]:
        sd = rec.get("strategy_def") if isinstance(rec, dict) else None
        if not isinstance(sd, dict) or "_portfolio" in sd or sd.get("_genoma_oculto"):
            raise ResearchError("Carteira aninhada, cíclica ou definição indisponível.")
        if (
            not isinstance(rec.get("symbol"), str)
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", rec["symbol"])
            or ".." in rec["symbol"]
        ):
            raise ResearchError("Símbolo .alg inválido.")
        if not re.fullmatch(r"[1-9]\d{0,4}[smhdw]", str(rec.get("interval", ""))):
            raise ResearchError("Intervalo .alg inválido.")
        if not any(sd.get(field) for field in ("entry", "entry_long", "entry_short")) and not sd.get(
            "_pair"
        ):
            raise ResearchError("Estratégia sem entrada reproduzível.")
        inds = sd.get("indicators", [])
        if not isinstance(inds, list) or len(inds) > 128 or not all(isinstance(i, dict) for i in inds):
            raise ResearchError("Lista de indicadores inválida.")
        if len({i.get("id") for i in inds}) != len(inds):
            raise ResearchError("Identificador de indicador ambíguo.")
        for ind in inds:
            if any(type(v) in (int, float) and abs(v) > 100000 for v in (ind.get("params") or {}).values()):
                raise ResearchError("Parâmetro excede o orçamento do motor.")


def immutable(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(value)
        temp.flush()
        os.fsync(temp.fileno())
        try:
            os.link(temp.name, path)
        except FileExistsError:
            if path.read_bytes() != value:
                raise ResearchError("Conteúdo da revisão mudou. Crie outra revisão.", 409)


def source_path(root, sha):
    if not re.fullmatch("[0-9a-f]{64}", sha):
        raise ResearchError("Hash .alg inválido.")
    return Path(root) / "research/alg/sources" / (sha + ".alg")


def members(package, destination):
    root = package["strategy"]
    pf = root["strategy_def"].get("_portfolio")
    defs = {r["id"]: r for r in pf["member_defs"]} if pf else {"unit": root}
    refs = pf["members"] if pf else [dict(strategy_id="unit")]
    if len(refs) != len(destination):
        raise ResearchError("Identidades .alg divergentes.")
    for i, (ref, dest) in enumerate(zip(refs, destination)):
        rec = defs[ref["strategy_id"]]
        sd = rec["strategy_def"]
        cfg = sd.get("_run_cfg") or {}
        yield dict(
            index=i,
            key=f"{i:04d}-{digest([ref, rec])[:16]}",
            sourceId=rec.get("id", ref["strategy_id"]),
            id=dest["id"],
            ref=ref,
            name=rec["name"],
            symbol=rec["symbol"],
            category=rec["category"],
            interval=rec["interval"],
            definitionHash=digest(sd),
            rules=sd,
            origin=cfg.get("destino"),
        )


def options(raw, reference):
    if not isinstance(raw, dict) or raw.keys() - {
        "capital",
        "reference",
        "sizing",
        "workers",
        "exclude",
        "days",
        "start",
        "end",
        "whatIf",
        "minPF",
        "source",
        "original",
        "maxAgeMs",
        "shadowCapital",
        "exitPolicy",
        "shadowExitPolicy",
        "exitSlippageBps",
        "paperFeed",
    }:
        raise ResearchError("Política de carteira inválida.")

    def positive(v):
        return type(v) in (float, int) and 0 < v <= 2**53 - 1

    if reference is not None and not positive(reference):
        raise ResearchError("Base de referência inválida no arquivo.")
    if reference and raw.get("reference", reference) != reference:
        raise ResearchError("Capital de referência divergente do arquivo.")
    ref = reference or raw.get("reference")
    capital = raw.get("capital", ref)
    sizing = raw.get("sizing", "original")
    if not positive(ref) or not positive(capital) or sizing not in ("original", "proportional"):
        raise ResearchError("Confirme o capital de referência, capital Paper e dimensionamento.")
    for key in ("minPF", "shadowCapital"):
        if key in raw and not positive(raw[key]):
            raise ResearchError("Valor inválido em " + key)
    for k, default, limit in (("workers", 1, 8), ("days", 180, 3650), ("maxAgeMs", 900000, DAY)):
        if type(raw.get(k, default)) is not int or not 1 <= raw.get(k, default) <= limit:
            raise ResearchError("Limite inválido em " + k)
    if "start" in raw or "end" in raw:
        if (
            any(type(raw.get(k)) is not int for k in ("start", "end"))
            or not 0 < raw["start"] < raw["end"] < 253402300800000
            or raw["end"] - raw["start"] > 3650 * DAY
            or raw.get("original")
            or "days" in raw
        ):
            raise ResearchError("Período conflitante ou inválido.")
    if type(raw.get("original", False)) is not bool or raw.get("original") and "days" in raw:
        raise ResearchError("Escolha um período.")
    exclude = raw.get("exclude", [])
    if (
        not isinstance(exclude, list)
        or not all(type(i) is int for i in exclude)
        or len(exclude) != len(set(exclude))
    ):
        raise ResearchError("Lista de exclusões ambígua.")
    if "exitPolicy" in raw or "shadowExitPolicy" in raw:
        from .roi_terms import runtime
        api = runtime()
        raw = dict(raw, exitSource=api.SOURCE)
        slip = raw.get("exitSlippageBps")
        if type(slip) not in (int, float) or not 0 <= slip < 10000:
            raise ResearchError("Informe o slippage de saída em bps para o replay .alg.")
        for k in ("exitPolicy", "shadowExitPolicy"):
            if k in raw:
                raw[k] = api.validate(raw[k])
                if raw[k]["history"]["mode"] != "simulated_margin":
                    raise ResearchError("Carteira .alg usa a margem simulada da própria carteira.")
                for r in [raw[k], *raw[k].get("variants", {}).values()]:
                    if r.get("takeProfit", {}).get("enabled"):
                        api.select(r, None)
    elif "exitSlippageBps" in raw:
        raise ResearchError("Slippage de TP sem política.")
    if raw.get("source") not in (None, "bybit_api"):
        raise ResearchError("Origem sem adaptador de histórico.")
    if raw.get("paperFeed", "local") not in ("local", "bybit-public"):
        raise ResearchError("Fonte Paper sem integração.")
    return dict(
        {"workers": 1, "maxAgeMs": 900000, **raw},
        reference=ref,
        capital=capital,
        sizing=sizing,
        exclude=sorted(exclude),
        mode="replay",
        health="observe",
        venue="paper",
        leverage=1,
        authorization="none",
        optimization=False,
    )


def verify(revision):
    if revision.get("protocol") != PROTOCOL or digest(
        {k: v for k, v in revision.items() if k != "revision"}
    ) != revision.get("revision"):
        raise ResearchError("Integridade da revisão .alg inválida.", 409)
    return revision
