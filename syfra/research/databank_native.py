"""Run with the AlgoMaker Python. Stage native imports so their implicit bank selection and
cross-bank deduplication cannot move existing setups out of another user's bank."""
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from mm_engine.databank import api, store

from .databank import MAX_ALG_BYTES
from .alg_contract import immutable, source_path, unique, validate_export
from .journal import ResearchError, valid_id


def rpc(method, params):
    try:
        result = getattr(api, "databank_" + method + "_rpc")(params, lambda *args, **kwargs: None)
    except Exception as exc:
        if "LICENSE_REQUIRED" in str(exc) or type(exc).__name__ == "LicencaRequerida":
            raise ResearchError("A licença instalada do AlgoMaker não autoriza esta operação do Databank. "
                                "Consulte o plano ou ative a chave em Settings → Licença do AlgoMaker.", 403) from exc
        raise
    if result.get("ok") is False:
        raise ResearchError(str(result.get("error") or "O Databank recusou a operação.")[:600], 422)
    return result


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ResearchError("Identificador do Databank ou da estratégia inválido.")
    return value


def banks():
    info = rpc("banks_list", {})
    return {"banks": [{k: item[k] for k in ("id", "name", "count")} for item in info["banks"]],
            "activeBankId": info["active"]}


def check_bank(bank_id):
    identifier(bank_id)
    if not any(bank["id"] == bank_id for bank in banks()["banks"]):
        raise ResearchError("Databank não encontrado.", 404)


def record_in(bank_id, rid):
    result = rpc("get", {"id": identifier(rid)})
    rec = result.get("record") if result.get("found") else None
    if not rec or rec.get("databank_id") != bank_id:
        raise ResearchError("Registro ausente no Databank selecionado.", 404)
    if not rec.get("strategy_def"):
        raise ResearchError("Registro sem definição de estratégia no Databank.", 409)
    return rec


def summary(rec):
    portfolio = rec["strategy_def"].get("_portfolio")
    return {"id": rec["id"], "name": rec["name"], "kind": "portfolio" if portfolio is not None else "strategy",
            "memberCount": len(portfolio["members"]) if portfolio is not None else None,
            "symbol": rec.get("symbol"), "interval": rec.get("interval")}


def definition_hash(strategy_def):
    wire = json.dumps(strategy_def, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(wire.encode()).hexdigest()


def resolve_members(bank_id, record_id, *, include_rules=False):
    """Return the root and its original ordered setup references, all checked in the same bank."""
    root = record_in(bank_id, record_id)
    info = summary(root)

    def member_summary(rec):
        view = summary(rec)
        if include_rules:
            view["definitionHash"] = definition_hash(rec["strategy_def"])
        return view

    if info["kind"] == "strategy":
        return info, [member_summary(root)]
    members = []
    for ref in root["strategy_def"]["_portfolio"]["members"]:
        member = member_summary(record_in(bank_id, ref["strategy_id"]))
        if member["kind"] != "strategy":
            raise ResearchError("A carteira contém uma referência que não identifica um setup.", 422)
        members.append(member)
    return info, members


def read_package(content):
    if isinstance(content, dict):
        content = json.dumps(content, ensure_ascii=False, allow_nan=False)
    if not isinstance(content, str) or not content.strip():
        raise ResearchError("Selecione um arquivo .alg.")
    source = content.encode("utf-8")
    if len(source) > MAX_ALG_BYTES:
        raise ResearchError("O limite por arquivo .alg é 32 MiB.", 413)
    try:
        package = json.loads(content.lstrip("\ufeff"), object_pairs_hook=unique)
    except ValueError as exc:
        raise ResearchError("O arquivo .alg contém JSON inválido.", 422) from exc
    if not isinstance(package, dict) or package.get("format") != "alg":
        raise ResearchError("O arquivo precisa ser uma exportação .alg do AlgoMaker.", 422)
    if package.get("locked"):
        raise ResearchError("O .alg está travado e não contém as regras para testar o setup. Importe uma exportação completa.", 422)
    strategy = package.get("strategy")
    definition = strategy.get("strategy_def") if isinstance(strategy, dict) else None
    if not isinstance(definition, dict) or not definition:
        raise ResearchError("Arquivo .alg sem definição de estratégia.", 422)
    validate_export(package)
    pf = definition.get("_portfolio")
    if pf is None and not package.get("is_portfolio"):
        return package, hashlib.sha256(source).hexdigest(), None
    if not isinstance(pf, dict) or not isinstance(pf.get("members"), list) or not pf["members"]:
        raise ResearchError("Carteira .alg sem composição válida.", 422)
    defs = pf.get("member_defs")
    refs = [r.get("strategy_id") if isinstance(r, dict) else None for r in pf["members"]]
    if not isinstance(defs, list) or not all(isinstance(d, dict) and isinstance(d.get("id"), str)
                                              and isinstance(d.get("strategy_def"), dict)
                                              and d["strategy_def"] for d in defs):
        raise ResearchError("A carteira .alg precisa incluir as definições dos membros.", 422)
    by_id = {d["id"] for d in defs}
    if len(by_id) != len(defs) or not all(isinstance(r, str) and r in by_id for r in refs):
        raise ResearchError("A composição .alg contém uma referência sem definição única.", 422)
    return package, hashlib.sha256(source).hexdigest(), len(refs)


def columns(db, schema):
    return [row[1] for row in db.execute(f"PRAGMA {schema}.table_info(strategies)")]


def copy_rows(db, src, dest, where, params):
    names = columns(db, dest)
    if not names or set(names) != set(columns(db, src)) or "databank_id" not in names:
        raise ResearchError("O esquema do Databank é incompatível com o runtime instalado.", 409)
    quoted = ['"' + n.replace('"', '""') + '"' for n in names]
    projection = ["?" if n == "databank_id" else "s." + q for n, q in zip(names, quoted)]
    db.execute(f"INSERT INTO {dest}.strategies ({','.join(quoted)}) SELECT {','.join(projection)} "
               f"FROM {src}.strategies s WHERE {where}", params)


def readonly(path):
    return Path(path).resolve().as_uri() + "?mode=ro"


def verify_setup(expected, actual, package_policy=None):
    # Imported names may acquire a suffix. Compare the substantive native definitions, including
    # execution, risk, run configuration and historical data references. Never return their body.
    if not actual or any(expected.get(k) != actual.get(k) for k in ("symbol", "interval", "category", "bars")):
        raise ResearchError("O contrato ou o histórico de um setup importado diverge do .alg.", 409)
    name = expected.get("name")
    if isinstance(name, str) and name and not re.fullmatch(re.escape(name) + r"(?: \(\d+\))?", actual["name"]):
        raise ResearchError("O nome do registro reutilizado não corresponde ao setup do .alg.", 409)

    def rules(sd):
        return {k: v for k, v in sd.items() if k not in ("name", "_portfolio")}

    expected_rules = rules(expected["strategy_def"])
    if package_policy and "_portfolio" not in expected["strategy_def"]:
        expected_rules["_protection_policy"] = package_policy
    if expected_rules != rules(actual["strategy_def"]):
        raise ResearchError("As regras originais de um setup não correspondem às gravadas. A importação foi interrompida.", 409)


def verify_package(package, bank, root_id):
    src = package["strategy"]
    # Compare only against a supplied open package or an authorized native export.
    # Use the same read to check bank, identity and rules. Never publish the stored AST.
    def checked(ident):
        rec = store.get_strategy(identifier(ident))
        if not rec or rec.get("databank_id") != bank or rec.get("id") != ident:
            raise ResearchError("Registro ausente no Databank selecionado.", 404)
        return rec

    stored = checked(root_id)
    record = summary(stored)
    verify_setup(src, stored, package.get("protection_policy"))
    source_pf = src["strategy_def"].get("_portfolio")
    if record["memberCount"] != (len(source_pf["members"]) if source_pf is not None else None):
        raise ResearchError("O AlgoMaker gravou uma composição diferente da carteira original.", 409)
    if source_pf is None:
        return record, [record]
    result_pf = stored["strategy_def"]["_portfolio"]

    def composition(pf):
        return {k: v for k, v in pf.items() if k not in ("member_defs", "members")}

    source_composition = composition(source_pf)
    if package.get("protection_policy"):
        source_composition["protection_policy"] = package["protection_policy"]
    if source_composition != composition(result_pf):
        raise ResearchError("A configuração da carteira gravada diverge do .alg.", 409)
    definitions = {d["id"]: d for d in source_pf["member_defs"]}
    mapping = {}
    members = []
    for src_ref, dst_ref in zip(source_pf["members"], result_pf["members"]):
        source, dest = src_ref["strategy_id"], dst_ref["strategy_id"]
        if mapping.setdefault(source, dest) != dest or {**src_ref, "strategy_id": dest} != dst_ref:
            raise ResearchError("Identidade ou peso de um membro da carteira foi alterado.", 409)
        actual = checked(dest)
        if "_portfolio" in actual["strategy_def"]:
            raise ResearchError("A carteira contém uma referência que não identifica um setup.", 422)
        verify_setup(definitions[source], actual)
        members.append(summary(actual))
    if len(mapping) != len(set(mapping.values())):
        raise ResearchError("O AlgoMaker agrupou setups distintos do .alg. A carteira não foi gravada.", 409)
    return record, members


def bank_index(bank):
    """Use the native portfolio marker to order the entire bank before pagination."""
    rows = []
    while True:
        page = rpc("list", dict(databank_id=bank, offset=len(rows), limit=200, sort="created_at", desc=True))
        rows.extend(page["rows"])
        if not page["rows"] or len(rows) >= page["total"]:
            break
    if len(rows) != page["total"] or len({row["id"] for row in rows}) != len(rows):
        raise ResearchError("O Databank mudou durante a leitura. Atualize a lista.", 409)
    return sorted(rows, key=lambda row: row.get("generator_id") != "portfolio")


def stage(data):
    package, _, expected = read_package(data["content"])
    active = banks()["activeBankId"]
    # Reuse existing setups from the chosen bank according to AlgoMaker's native matching rules.
    with closing(sqlite3.connect(store.DB_PATH, uri=True)) as db, db:
        db.execute("ATTACH DATABASE ? AS original", (readonly(data["sourceDb"]),))
        copy_rows(db, "original", "main", "s.databank_id=?", (active, data["bankId"]))
        db.execute("CREATE TABLE existing_ids(id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO existing_ids SELECT id FROM strategies")
    # The native importer rewrites IDs in its input dict. Feed text to keep the source
    # definition available for an independent comparison of every original member.
    imported = rpc("import_alg", {"content": json.dumps(package, ensure_ascii=False), "databank_id": active, "autofetch": False})
    record, members = verify_package(package, active, imported["id"])
    with closing(sqlite3.connect(store.DB_PATH)) as db, db:
        db.execute("CREATE TABLE imported_ids(id TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO imported_ids VALUES(?)", [(i,) for i in {record["id"], *(m["id"] for m in members)}])
    return {"record": record, "verifiedMembers": expected or 0, "bankId": data["bankId"], "stageDb": str(store.DB_PATH)}


def publish(bank_id, staged_db):
    # Only the short final transaction writes to the real Databank. A concurrent edit or a
    # disappeared bank aborts the entire publication, including the portfolio root.
    with closing(sqlite3.connect(store.DB_PATH, uri=True, timeout=12)) as db, db:
        db.execute("ATTACH DATABASE ? AS staged", (readonly(staged_db),))
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM databanks WHERE id=?", (bank_id,)).fetchone():
            raise ResearchError("O Databank selecionado deixou de existir durante a importação.", 409)
        changed = db.execute("""SELECT 1 FROM staged.imported_ids i JOIN staged.existing_ids e USING(id)
            JOIN staged.strategies s USING(id) LEFT JOIN main.strategies d USING(id)
            WHERE d.id IS NULL OR d.databank_id IS NOT ? OR d.strategy_def != s.strategy_def
               OR d.symbol IS NOT s.symbol OR d.interval IS NOT s.interval
               OR d.category IS NOT s.category OR d.bars IS NOT s.bars LIMIT 1""", (bank_id,)).fetchone()
        if changed:
            raise ResearchError("Um setup existente mudou durante a importação. Repita a operação.", 409)
        copy_rows(db, "staged", "main", "s.id IN (SELECT id FROM staged.imported_ids EXCEPT SELECT id FROM staged.existing_ids)",
                  (bank_id,))
        missing = db.execute("""SELECT 1 FROM staged.imported_ids i LEFT JOIN main.strategies d
            ON d.id=i.id AND d.databank_id=? WHERE d.id IS NULL LIMIT 1""", (bank_id,)).fetchone()
        if missing:
            raise ResearchError("A gravação não pôde verificar todos os membros no banco escolhido.", 409)


def import_package(root, data):
    bank = data.get("bankId")
    check_bank(bank)
    req = data.get("requestId")
    if not valid_id(req):
        raise ResearchError("Identificador do pedido de importação inválido.")
    package, digest, expected = read_package(data.get("content"))
    def remember():
        raw = data["content"]
        if isinstance(raw,dict):
            raw = json.dumps(raw, ensure_ascii=False, allow_nan=False)
        immutable(source_path(root,digest),raw.encode("utf-8"))

    folder = Path(root) / "research"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    database = str(Path(store.DB_PATH).resolve())
    with (folder / "databank-import.lock").open("a+b") as lock, closing(sqlite3.connect(folder / "databank-import.sqlite3")) as journal:
        fcntl.flock(lock, fcntl.LOCK_EX)
        journal.execute("CREATE TABLE IF NOT EXISTS requests(req TEXT PRIMARY KEY, db TEXT, bank TEXT, digest TEXT)")
        journal.execute("CREATE TABLE IF NOT EXISTS imports(db TEXT, bank TEXT, digest TEXT, record TEXT, PRIMARY KEY(db,bank,digest))")
        key = (database, bank, digest)
        with journal:
            journal.execute("INSERT OR IGNORE INTO requests VALUES(?,?,?,?)", (req, *key))
            if journal.execute("SELECT db,bank,digest FROM requests WHERE req=?", (req,)).fetchone() != key:
                raise ResearchError("O identificador já pertence a outro arquivo ou Databank.", 409)
        previous = journal.execute("SELECT record FROM imports WHERE db=? AND bank=? AND digest=?", key).fetchone()
        prior = rpc("get", {"id": previous[0]}).get("record") if previous else None
        if prior and prior.get("databank_id") == bank:
            record, _ = verify_package(package, bank, previous[0])
            remember()
            return {"record": record, "verifiedMembers": expected or 0, "bankId": bank, "sha256": digest}
        with TemporaryDirectory(prefix="alg-", dir=folder) as tmp:
            result = subprocess.run([sys.executable, "-B", "-m", "research.databank_native", "_stage"],
                                    input=json.dumps({"sourceDb": database, "bankId": bank, "content": data["content"]}, ensure_ascii=False),
                                    env={**os.environ, "MM_DATA_HOME": tmp}, text=True, encoding="utf-8", capture_output=True,
                                    check=True, timeout=155)
            reply = json.loads(result.stdout)
            if reply["status"] != 200:
                raise ResearchError(reply["body"]["error"], reply["status"])
            receipt = reply["body"]
            # Persist the generated identity before publication: a retry after a process crash
            # can distinguish a committed import from an uncommitted one.
            with journal:
                journal.execute("INSERT OR REPLACE INTO imports VALUES(?,?,?,?)", (*key, receipt["record"]["id"]))
            publish(bank, receipt.pop("stageDb"))
            remember()
            return {**receipt, "sha256": digest}


def dispatch(action, root, data):
    if action == "portfolio":
        from .alg_campaign import command
        return command(root,data)
    if action == "_stage":
        return stage(data)
    if action == "export":
        from .algomaker_license import load_panel_license
        load_panel_license()
    if action == "banks":
        return banks()
    if action == "import":
        return import_package(root, data)
    bank = data.get("bankId")
    check_bank(bank)
    if action == "records":
        offset, limit = data.get("offset", 0), data.get("limit", 50)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ResearchError("Paginação do Databank inválida.")
        listing = bank_index(bank)
        return {"records": [summary(record_in(bank, row["id"])) for row in listing[offset:offset + limit]],
                "total": len(listing), "offset": offset}
    if action == "export":
        record, _ = resolve_members(bank, data.get("recordId"))
        result = rpc("export_alg", {"id": record["id"]})
        return {"filename": Path(result["filename"]).name, "content": result["content"]}
    raise ResearchError("Operação de Databank inválida.")


def main():
    try:
        body = dispatch(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None, json.load(sys.stdin))
        status = 200
    except ResearchError as exc:
        body, status = {"error": str(exc)}, exc.status
    except (KeyError, ValueError, TypeError, RecursionError, AttributeError, OverflowError):
        body, status = {"error": "Documento ou resposta do Databank inválido."}, 422
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        body, status = {"error": "Falha de leitura ou gravação no Databank local."}, 503
    print(json.dumps({"body": body, "status": status}, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
