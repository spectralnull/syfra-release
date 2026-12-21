"""Offline destination history diagnostics. No account reads or execution transport."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from . import roi_terms
from .targets import TargetIssue


def runtime():
    roi_terms.runtime()
    import destination_replay
    return destination_replay


# A frozen leverage observation is a native historical ROI input even when
# no execution tape exists. Only the worker's own prefix requests its additional
# portfolio replay. Keep these two contracts distinct in the campaign hash.
DISTANCE_SOURCE = "syfra-distance-v1/"


def references(snapshot):
    if not snapshot.get("replayGap"):
        return runtime().references(snapshot)

    # syfra-distance-v1 binds the original snapshot, including the build that
    # captured it. A portfolio replay is not executed for this kind of input.
    engine = dict(snapshot["engine"])
    recorded_source = engine.pop("source", None)
    expected_engine = {"version": "destination-replay@1", "venue": "bingx", "equity": "isolated-linear"}
    if ("marketHash" in snapshot or snapshot["errors"] or not snapshot["contracts"]
            or snapshot["expected"] != len(snapshot["contracts"])
            or engine != expected_engine or not re.fullmatch("[a-f0-9]{64}", recorded_source or "")):
        raise ValueError("Incompatible distance snapshot")
    source = DISTANCE_SOURCE + snapshot["id"] + "/" + roi_terms.runtime().revision(snapshot)
    refs = {}
    for symbol, row in snapshot["contracts"].items():
        for side in ("long", "short"):
            leverage = row["leverage"][side]
            if (type(leverage) is not int or leverage < 1 or not row["version"]
                    or type(row["observedMs"]) is not int or row["observedMs"] <= 0):
                raise ValueError("Invalid leverage observation")
            refs[symbol + ":" + side] = dict(source=source, version=row["version"],
                                            observedMs=row["observedMs"], leverage=leverage)
    return refs


class ReplayBlocked(TargetIssue):
    """A local availability failure. Only the host may surface its details."""


def _manifest_reason(path, snapshot, failure):
    # Explain a rejection by the worker. This never accepts a document, and
    # never interpolates source, identity, arbitrary JSON or OS messages.
    if isinstance(failure, (json.JSONDecodeError, UnicodeError)):
        return "manifest.json com JSON inválido"
    if isinstance(failure, OSError):
        return "falha de leitura do histórico"
    try:
        if path.is_symlink() or path.stat().st_size > 4_000_000:
            return "manifest.json inválido ou grande demais"
        doc = json.loads(path.read_bytes())
        if not isinstance(doc, dict) or doc.get("version") != "bingx-execution@1":
            return "formato do manifesto incompatível com bingx-execution@1"
        if doc.get("venue") != "bingx" or doc.get("environment") != snapshot["environment"]:
            return "corretora ou ambiente divergente"
        if doc.get("binding") != snapshot["binding"]:
            return "histórico vinculado a outra conta ou sem vínculo"
        if (doc.get("startMs"), doc.get("endMs")) != runtime().interval(snapshot):
            return "período do histórico divergente"
        if doc.get("marginMode") != "isolated":
            return "histórico sem margem isolada"
        if not doc.get("source") or doc.get("complete") is not True:
            return "histórico incompleto ou sem fonte declarada"
        if snapshot.get("marketHash") and roi_terms.runtime().revision(doc) != snapshot["marketHash"]:
            return "manifesto alterado após a prévia"
        symbols = doc.get("symbols")
        if not isinstance(symbols, dict) or not symbols:
            return "manifesto sem contratos"
        missing = sorted(snapshot["contracts"].keys() - symbols.keys())
        if missing:
            return _missing("contratos no manifesto", snapshot, missing)
        flags = {"lastComplete":"LAST", "markComplete":"MARK", "bookComplete":"livro", "fundingComplete":"funding"}
        for symbol in snapshot["contracts"]:
            if not re.fullmatch("[A-Z0-9_-]+USDT", symbol):
                return "identificador de contrato inválido"
            if str(failure) == "Inconsistent replay checksum for " + symbol:
                return f"SHA-256 divergente em {symbol}.jsonl.gz"
            item = symbols[symbol]
            if not isinstance(item, dict):
                return f"metadados inválidos para {symbol}"
            gaps = [label for flag, label in flags.items() if item.get(flag) is not True]
            if gaps:
                return f"{symbol} sem cobertura completa de {', '.join(gaps)}"
            if str(failure) == "Incomplete replay for " + symbol:
                return f"confira contrato, versão, intervalos, funding e SHA-256 de {symbol}"
    except (ValueError, OSError, TypeError, KeyError, RecursionError):
        pass
    return "manifesto ou metadados dos contratos inválidos"


def _missing(label, snapshot, missing):
    total = len(snapshot["contracts"])
    examples = [s for s in missing if re.fullmatch("[A-Z0-9_-]{1,60}USDT", s)][:3]
    return f"{total-len(missing)}/{total} {label}. Pendências ({len(missing)}) · {', '.join(examples)}"


def check_history(root, snapshot, *, verify_files=False):
    """Check local prerequisites first. Only the canonical worker validates a tape."""
    worker = runtime()
    folder = worker.market_dir(root, snapshot)
    path = folder/"manifest.json"
    try:
        if path.is_symlink():
            raise ValueError("Invalid market manifest")
        if not path.is_file():
            reason = "manifest.json inválido" if path.exists() else "manifest.json ausente"
        else:
            doc = worker.check_market(root, snapshot, verify_files=False)
            if not isinstance(doc.get("symbols"), dict) or not doc["symbols"]:
                raise ValueError("Missing contracts")
            missing = []
            for symbol in snapshot["contracts"]:
                tape = folder/(symbol+".jsonl.gz")
                if tape.is_symlink() or not tape.is_file() or not tape.stat().st_size:
                    missing.append(symbol)
            if not missing:
                return worker.check_market(root, snapshot) if verify_files else doc
            reason = _missing("arquivos de mercado presentes e não vazios", snapshot, missing)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        reason = _manifest_reason(path, snapshot, exc)
    interval = f"Fim exclusivo em {snapshot['period']} UTC"
    if snapshot["days"]:
        start, _ = worker.interval(snapshot)
        first = datetime.fromtimestamp(start/1000, timezone.utc).date().isoformat()
        interval = f"{snapshot['days']} dias UTC de {first} até {snapshot['period']} (fim exclusivo)"
    relative = path.relative_to(root).as_posix()
    raise ReplayBlocked("blocked", f"Replay BingX pendente · {reason}.\n{interval}.\n"
                        f"Confira o histórico de execução na pasta da conta em {relative} e retome o pedido. "
                        "A alavancagem atual não substitui o histórico de mercado.")


def inspect_capture(path, *, scan=False):
    """Inspect an existing private snapshot without a research submission."""
    worker = runtime()
    try:
        if (not re.fullmatch(r"[a-f0-9]{64}\.json", path.name)
                or path.parent.parts[-2:] != ("research", "distance")
                or path.is_symlink() or not path.is_file() or path.stat().st_size > 4_000_000):
            raise ValueError("Bad capture path")
        root = path.parents[2]
        ref = dict(id=json.loads(path.read_bytes())["id"], sha256=path.stem)
        data = worker.load_snapshot(root, ref)
        if data["expected"] != len(data["contracts"]) or type(data["days"]) is not int or data["days"] < 1:
            raise ValueError("Incomplete capture")
        references(data)
        folder = worker.market_dir(root, data)
        start, end = worker.interval(data)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError, RecursionError):
        raise ReplayBlocked("blocked", "Captura inválida, incompleta ou incompatível com o motor local.") from None
    doc = check_history(root, data, verify_files=True)
    result = f"Captura {path.stem[:12]} · manifesto e SHA-256 válidos. Contratos conferidos · {data['expected']}."
    if scan:
        from factory.execution_replay import decimal, market, stream
        import zlib
        rows = 0
        for symbol in data["contracts"]:
            try:
                for _, _, row in stream(folder/(symbol+".jsonl.gz"), symbol, start, end, doc["symbols"][symbol]):
                    market(row)
                    if "funding" in row:
                        decimal(row["funding"])
                    rows += 1
            except (ValueError, TypeError, KeyError, ArithmeticError, OSError, EOFError, RecursionError, zlib.error):
                raise ReplayBlocked("blocked", f"{symbol} · série inválida. Confira preços, intervalos, "
                                    "livro, custos, limites e funding.") from None
        result += f" {rows} observações verificadas."
    else:
        result += " Conteúdo das séries ainda não verificado."
    return result + " Sem simulação de carteira ou autorização Live."


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Confere o histórico BingX local sem iniciar uma pesquisa.")
    parser.add_argument("capture", type=Path, help="research/distance/<sha256>.json da conta")
    parser.add_argument("--scan", action="store_true", help="Lê também todas as observações, uma série por vez")
    args = parser.parse_args()
    try:
        print(inspect_capture(args.capture, scan=args.scan))
    except ReplayBlocked as exc:
        print(str(exc))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
