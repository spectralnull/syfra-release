"""Register and run the historical OMEX heatmap study through /pesquisa."""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
import json
import os
import re
import sqlite3
from tempfile import NamedTemporaryFile

from .journal import ResearchError, folder, get, public, session, valid_id
from .targets import PAPER


PRESET = "omex_heatmap_position_flow_mss@1.0.0"
TRAINING_DAYS = 30
OOS_DAYS = 30
SPREAD_LIMIT_BPS = 15
ENTRY_WINDOW_SECONDS = 120
EXIT_HORIZON_BARS = 8
REPORT_LIMIT = 30 * 1024 * 1024
SYMBOL_PATTERN = r"[A-Z0-9][A-Z0-9-]{0,51}USDT"
SELECTED_UNIVERSE = "selected_crypto_usdt_perpetuals"
DEFAULTS = {
    "preset": PRESET,
    "intent": "start_research",
    "venue": "bybit_linear",
    "symbolUniverse": "listed_crypto_usdt_perpetuals",
    "timeframe": "15m",
    "entryWindowSeconds": ENTRY_WINDOW_SECONDS,
    "oosDays": OOS_DAYS,
    "trainingDays": TRAINING_DAYS,
}


def study_manifest(manifest):
    """Extend the capabilities served by the local Factory bridge."""
    result = deepcopy(manifest)
    fields = result["profileSchema"]["properties"]
    for field in ("preset", "intent"):
        schema = fields[field]
        original = schema.pop("const", None)
        choices = schema.setdefault("enum", [original] if original else [])
        if DEFAULTS[field] not in choices:
            choices.append(DEFAULTS[field])
    fields.setdefault("timeframe", {"type": "string", "enum": ["15m"]})
    fields.setdefault("entryWindowSeconds", {"type": "integer", "minimum": 1})
    fields.setdefault("oosDays", {"type": "integer", "minimum": 1})
    if SELECTED_UNIVERSE not in fields["symbolUniverse"].get("enum", []):
        universe = fields["symbolUniverse"].pop("const", DEFAULTS["symbolUniverse"])
        fields["symbolUniverse"].setdefault("enum", [universe]).append(SELECTED_UNIVERSE)
    fields.setdefault("symbols", {"type": "array", "minItems": 1, "maxItems": 256,
                                  "items": {"type": "string", "pattern": f"^{SYMBOL_PATTERN}$"}})
    fields["trainingDays"] = {"type": "integer", "minimum": 1, "maximum": 365}
    result.setdefault("presetDefaults", {})[PRESET] = DEFAULTS.copy()
    result.setdefault("registeredStrategies", {})[PRESET] = {
        "label": "OMEX heatmap · Position Flow · MSS",
        "intent": "start_research",
        "destinations": ["paper"],
        "profileFields": [*DEFAULTS, "symbols"],
        "data": "O estudo lê candles Bybit, clusters OMEX, funding, spread e Position Flow pelo túnel OMEX e deriva a estrutura de 2h dos candles fechados.",
        "signal": "Rejeição e continuação em Bybit 15m; entrada no contexto 2h ou no rompimento posterior do pivô congelado.",
        "evaluation": "16 variantes. Calibração anterior ao OOS. O limite de 15 bps usa o spread observado no corte para a análise de referência e na janela de 120 s para a admissão simulada.",
        "historicalOnly": True,
    }
    result["unsupported"] = ["heatmap de liquidações fora da fonte do estudo histórico OMEX"
                             if item == "heatmap de volume monetário de liquidações" else item
                             for item in result.get("unsupported", [])]
    return result


def is_study(profile):
    return isinstance(profile, dict) and profile.get("preset") == PRESET


def mentions_study(text):
    from .validation import plain

    normalized = plain(text)
    return PRESET in normalized or (
        "heatmap" in normalized and "position flow" in normalized and
        ("omex" in normalized or ("rejeicao" in normalized and "continuacao" in normalized))
    )


def normalize_profile(profile, explicit=None):
    if not is_study(profile) or set(profile) - (DEFAULTS.keys() | {"symbols"}):
        raise ResearchError("Use somente os campos do preset histórico OMEX publicados pelo Factory.")
    if explicit is not None and (not isinstance(explicit, list) or
                                 any(not isinstance(key, str) or key not in profile for key in explicit)):
        raise ResearchError("Origem dos parâmetros do estudo OMEX inválida.")
    normalized = {**DEFAULTS, **profile}
    symbols = normalized.get("symbols")
    if symbols is not None:
        if (not isinstance(symbols, list) or not 1 <= len(symbols) <= 256 or
                any(not isinstance(item, str) or not re.fullmatch(SYMBOL_PATTERN, item) for item in symbols) or
                len(symbols) != len(set(symbols))):
            raise ResearchError("Informe contratos perpétuos USDT válidos para o estudo OMEX.")
        normalized["symbols"] = sorted(symbols)
    expected_universe = SELECTED_UNIVERSE if symbols is not None else DEFAULTS["symbolUniverse"]
    if "symbolUniverse" not in profile:
        normalized["symbolUniverse"] = expected_universe
    if normalized["symbolUniverse"] != expected_universe:
        raise ResearchError("Use o universo selecionado ao enviar uma lista de contratos OMEX.")
    for field in ("preset", "intent", "venue", "timeframe", "entryWindowSeconds", "oosDays"):
        if type(normalized[field]) is not type(DEFAULTS[field]) or normalized[field] != DEFAULTS[field]:
            raise ResearchError(f"O preset OMEX exige {field}={DEFAULTS[field]}.")
    days = normalized["trainingDays"]
    if type(days) is not int or not 1 <= days <= 365:
        raise ResearchError("Use de 1 a 365 dias de calibração anteriores ao período fora da amostra.")
    if days != TRAINING_DAYS and explicit is not None and "trainingDays" not in explicit:
        raise ResearchError("Confirme a janela de calibração definida no texto em explicitFields.")
    return normalized


def timestamp(ms):
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat().replace("+00:00", "Z")


def study_period(period_end, days):
    end = datetime.combine(date.fromisoformat(period_end), datetime.min.time(), UTC)
    start = end - timedelta(days=OOS_DAYS)
    training = start - timedelta(days=days)
    return tuple(int(point.timestamp() * 1000) for point in (training, start, end))


def report_path(root, ident):
    if not valid_id(ident):
        raise ResearchError("Identificador de pesquisa inválido.")
    return folder(root) / "omex-studies" / (ident + ".json")


def write_report(path, report):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = stream.name
            json.dump(report, stream, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            stream.flush()
            if os.fstat(stream.fileno()).st_size > REPORT_LIMIT:
                raise ResearchError("Relatório OMEX excedeu o limite. Execute por grupos de ativos.", 413)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and os.path.exists(temporary):
            os.unlink(temporary)


def read_report(root, ident):
    from .admission import check_destination

    path = report_path(root, ident)
    with session(root) as db:
        row = get(db, ident)
        check_destination(json.loads(row["resolved_target"] or "null") or PAPER)
        receipt = json.loads(row["receipt"] or "null")
        if row["status"] != "accepted" or not receipt or "omexStudy" not in receipt:
            raise ResearchError("Relatório OMEX indisponível para este pedido.", 404)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResearchError("Não foi possível ler o relatório OMEX salvo.", 503) from exc


def queue(root, row, profile, explicit):
    from .admission import check_destination

    ident, version = row["id"], row["version"]
    profile = normalize_profile(profile, explicit)
    if not isinstance(explicit, list):
        raise ResearchError("Origem dos parâmetros do estudo OMEX inválida.")
    if (json.loads(row["selected_target"] or "null") or PAPER)["venue"] != "paper":
        raise ResearchError("Selecione Paper para executar o estudo histórico OMEX.", 409)
    check_destination(PAPER)
    with session(root) as db:
        current = get(db, ident)
        if current["version"] != version or current["status"] != "interpreting":
            return public(current)
        if current["profile"] and json.loads(current["profile"]) != profile:
            raise ResearchError("Este pedido já está vinculado a outro perfil.", 409)
        db.execute("UPDATE request_targets SET resolved=? WHERE request_id=?", (json.dumps(PAPER), ident))
        db.execute("""UPDATE requests SET status='interpreted',profile=?,explicit=?,
                      message='Preparando o estudo histórico OMEX.' WHERE id=?""",
                   (json.dumps(profile, sort_keys=True), json.dumps(sorted(set(explicit))), ident))
        return public(get(db, ident))


def run_pending(root, row):
    from .omex_evaluation import evaluate_study

    ident, version = row["id"], row["version"]
    profile = json.loads(row["profile"])
    path = report_path(root, ident)
    period = study_period(row["period_end"], profile["trainingDays"])

    def progress(message):
        try:
            with session(root) as db:
                db.execute("UPDATE requests SET message=? WHERE id=? AND version=? AND status='interpreted'",
                           (message, ident, version))
        except sqlite3.OperationalError:
            # A transient journal lock must not interrupt the ongoing read-only acquisition.
            pass

    if path.is_file():
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ResearchError("Não foi possível recuperar o relatório OMEX deste pedido.", 503) from exc
        if report.get("profile") != profile or report.get("requestId") != ident:
            raise ResearchError("O relatório salvo pertence a outra seleção de pesquisa.", 409)
    else:
        report = evaluate_study(profile, *period, progress=progress)
        report.update(requestId=ident, profile=profile)
        progress("Salvando o relatório do estudo OMEX.")
        write_report(path, report)
    summary = report["summary"]
    receipt = {"requestId": ident, "revision": row["revision"], "campaignId": f"omex-study-{ident}",
               "omexStudy": {**summary, "coverage": summary["coverage"][:50]}}
    message = ("Relatório OMEX concluído." if summary["cohortStatus"] == "complete" else
               "Relatório OMEX concluído com lacunas de cobertura. Consulte os cortes por ativo.")
    with session(root) as db:
        db.execute("UPDATE requests SET status='accepted',message=?,receipt=? WHERE id=? AND version=? AND status='interpreted'",
                   (message, json.dumps(receipt, ensure_ascii=False), ident, version))
        return public(get(db, ident))
