"""Small explicit /pesquisa grammar. An ambiguous request stops at the picker."""

import re
import unicodedata

from .journal import ResearchError


def norm(text):
    return " ".join(
        unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold().split()
    )


def parse(text):
    value = norm(text)
    out = {}
    if re.search(
        r"\b(?:otimize|otimizar|enforce|mineracao|substitua|whatif|exclua|remova|alavancagem|risco)\b",
        value,
    ):
        raise ResearchError("Revise filtros, exclusões e limites no formulário da carteira.")
    for key, pattern in (("days", r"(\d+) dias"), ("workers", r"(\d+) (?:workers|nucleos)")):
        matches = set(re.findall(pattern, value))
        if len(matches) > 1:
            raise ResearchError("Há limites conflitantes em " + key)
        if matches:
            out[key] = int(matches.pop())
    if re.search(r"\b(?:20\d{2}[-/]\d{1,2}|pf|drawdown|taxas?|slippage|spread)\b", value):
        raise ResearchError(
            "Período ou restrições adicionais. Use as datas UTC e a política explícita no Databank."
        )
    if "proporcional" in value and "dimensionamento original" in value:
        raise ResearchError("Confirme o dimensionamento no formulário.")
    if "periodo original" in value:
        out["original"] = True
    values = re.findall(r"(?:^|\s)(\d+(?:\.\d{3})*(?:,\d+)?)\s*usdt\b", value)
    if re.search(r"\d\s*usdt", value) and not values or len(values) > 2:
        raise ResearchError("Confirme os capitais no formulário.")
    if len(set(values)) > 1 and "referencia" not in value:
        raise ResearchError("Identifique o capital de referência e o da carteira.")
    if values:
        if "referencia" in value:
            out["reference"] = float(values[0].replace(".", "").replace(",", "."))
        out["capital"] = float(values[-1].replace(".", "").replace(",", "."))
    if "proporcional" in value:
        out["sizing"] = "proportional"
    return out


def lookup(text):
    from .databank_native import banks, rpc

    value = norm(text)
    bank_match = re.search(r"\bbanco\s*[:=]\s*([\w-]+)", value)
    rid = re.search(r"\bid\s*[:=]\s*([\w-]+)", value)
    choices = []
    for bank in banks()["banks"]:
        if bank_match and bank_match[1] not in (norm(bank["id"]), norm(bank["name"])):
            continue
        offset = 0
        while True:
            page = rpc(
                "list", dict(databank_id=bank["id"], offset=offset, limit=200, sort="created_at", desc=True)
            )
            for row in page["rows"]:
                label = norm(row["name"].split(" · ")[0])
                if (rid and rid[1] == norm(row["id"])) or (
                    not rid and label and re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", value)
                ):
                    choices.append(
                        dict(bankId=bank["id"], bank=bank["name"], recordId=row["id"], name=row["name"])
                    )
            offset += len(page["rows"])
            if not page["rows"] or offset >= page["total"]:
                break
    if not choices:
        raise ResearchError("Registro não encontrado. Informe o nome ou banco=ID e id=ID.")
    return choices
