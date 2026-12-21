"""Interpret one Windows desktop thesis. Only the operator can submit the reviewed draft."""
from decimal import Decimal
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Lock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from monitor_control import load_runtime

INSTRUCTIONS = """Você interpreta teses de pesquisa do syfra no Windows. O destino deste formulário é
a carteira Paper. A origem dos candles Bybit não escolhe uma conta de execução. Se o operador
pedir execução real, esclareça que precisa de um executor live Windows. Nunca substitua o destino.
Use o manifesto recebido e as ferramentas de pesquisa selecionadas. Quando algomaker_motor estiver
disponível consulte capacidades com grupo generator antes da proposta. O MCP adicional é auxiliar.
No MCP oficial remoto use apenas algomaker_comecar com {}. Não envie a tese a um MCP externo.
Use explorar_mineracao para consultar o manifesto, a gramática ou validar um perfil. Proponha uma
pesquisa via iniciar_pesquisa com profile, explicitFields e, quando o destino estiver expresso,
executionClause contendo o menor trecho literal. Esta ferramenta apenas devolve a proposta ao
operador para revisão. Nenhuma ferramenta da sessão inicia um worker ou movimenta uma conta.
Use timeframe=2h para o sweep em candles fechados de duas horas e timeframe=15m para quinze minutos.
A janela de admissão após o candle é independente do timeframe. Preserve cada escolha explícita. Campos omitidos usam os padrões do manifesto. Converta prazos para
segundos (120 s = 120, 1 hora = 3600), DD < para lt, DD ≤ para lte. PF > é exclusivo.
maxPositions é o número de vagas. Divisão de margem entre vagas usa paperExecution.positionSizing
margin_per_slot. Alavancagem, spread em bps e métodos de entrada, saída e stop vão em paperExecution.
O perfil de saída pelo extremo do candle e alvo fixo usa exitMode=sweep_wick_3r e riskRewardMultiple=N.
O método da ordem de saída pertence a paperExecution.exitMode. TechnicalSearch representa descoberta
de regras técnicas adicionais apenas quando solicitada. Siga os enums publicados. Para argumentos
inválidos, corrija a tradução com a resposta do compilador. Peça esclarecimento em português se a
intenção for ambígua ou uma condição não puder ser expressa. Não descarte regras. Só responda
tool_called depois de o host aceitar um perfil, e não anuncie início de campanha."""
PAPER = {"venue": "paper", "accountId": None}


class ResearchIssue(ValueError):
    pass


def destination(text, evidence=None):
    from research.targets import destination_clause, VENUE, fold
    part = destination_clause(text, [], evidence, market_entry=True)
    # The common resolver understands the full routing form. The desktop must also
    # keep an explicit short live instruction or a named wallet out of the default wallet.
    folded = fold(text)
    paper_word = r"(?:paper|simulad[ao]|simulacao)"
    for clause in re.split(r"[.;!?\n]|\b(?:mas|porem)\b", folded):
        if re.search(r"\b(?:nao|nunca|sem)\b", clause):
            continue
        if re.search(r"\b(?:ordens? reais|dinheiro real|corretora real|conta real)\b", clause):
            raise ResearchIssue("O pedido indica ordens reais. O destino deste formulário é uma carteira Paper.")
        if re.search(r"\b(?:execute|executar|opere|operar|envie|enviar|roteie|lance|abra|campanha)"
                     r"\s+(?:(?:as?|uma?|ordens?|entradas?|posicao|long|short)\s+){0,3}"
                     r"(?:para|n[ao]|pel[ao]|via|[aà])\s+(?:(?:a|conta|corretora)\s+)*"
                     r"(?:bybit|bingx|binance|okx|deribit|bitget|coinbase|kraken)\b", clause):
            raise ResearchIssue("A tese indica uma corretora para execução live. Selecione explicitamente Paper para simular.")
    if not part:
        part = ""
    # Drop the market-data part when it precedes a separately stated execution destination.
    if re.search(r"\b(?:velas?|candles?|dados|cotacoes?)\b", part):
        routing = re.search(r"\b(?:execute|executar|envie|destino|opere|operar)\b", part)
        if routing:
            part = part[routing.start():]
    venues = set(VENUE.findall(part))
    if re.search(r"\b" + paper_word + r"\b", part):
        venues.add("paper")
    if venues - {"paper"} or (re.search(r"\b(?:live|mainnet|testnet|vst)\b", part) and "paper" not in venues):
        raise ResearchIssue("A tese indica execução live. A campanha disponível neste launcher usa carteira Paper.")
    named_patterns = (
        r"\b(?:conta|carteira)\s+([a-z0-9_-]+)\s+simulad[ao]\b",
        r"\b(?:conta|carteira)\s+(?:paper|simulad[ao])\s+(?:chamada\s+)?[\x22'“]?([a-z0-9_-]+)",
        r"\b(?:carteira|conta)\s+[\x22'“]?([a-z0-9_-]+-paper[a-z0-9_-]*)\b",
    )
    ident = None
    for pattern in named_patterns:
        name = re.search(pattern, folded)
        if name and name[1] not in {"paper", "selecionada", "selecionado", "atual", "ativa", "para",
                                    "com", "como", "da", "do", "no", "na", "e"}:
            ident = name[1]
            break
    if part and not venues and not ident and not re.search(r"\b(?:selecionad[ao]|topbar|atual)\b", part):
        raise ResearchIssue("Confirme no texto qual carteira Paper deve receber a pesquisa.")
    return {"venue": "paper", "accountId": ident}


def validate_profile(text, raw, explicit, manifest):
    from research.validation import check_profile, leverage_terms, text_guard
    from research.paper_terms import check_paper_terms, requested_reward
    from research_profile import normalize_profile
    if not isinstance(raw, dict):
        raise ValueError("Informe um perfil do Factory.")
    profile = {**manifest["defaults"], **raw}
    check_profile(profile, explicit, manifest)
    guard = text_guard(text, [], profile, supports_strict_dd=True, supports_max_positions=True,
                       supports_wick_exit=True, timeframes=manifest["profileSchema"]["properties"]["timeframe"]["enum"])
    if guard:
        raise ResearchIssue(guard[1])
    lev, issue = leverage_terms(text, [], manifest["profileSchema"]["properties"]["paperExecution"]["properties"][
        "leverage"].get("maximum"), paper=True)
    if issue:
        raise ResearchIssue(issue[1])
    reward = requested_reward(text, [])
    if reward is not None and (profile.get("exitMode") != "sweep_wick_3r" or
                               reward != Decimal(str(profile.get("riskRewardMultiple", 3)))):
        raise ValueError(f"Preserve o múltiplo de {reward}R no perfil.")
    if profile.get("requireLeverage10x"):
        raise ValueError("Use paperExecution.leverage para definir a alavancagem Paper.")
    check_paper_terms(text, [], profile, lev)
    return normalize_profile(profile)


def codex_node(release):
    node = release / "runtime/node/node.exe"
    if not node.is_file():
        program_files = os.environ.get("ProgramFiles")
        if not program_files:
            raise ResearchIssue("Extraia o pacote completo do syfra para executar o CLI Codex.")
        node = Path(program_files) / "nodejs/node.exe"
    if not node.is_file():
        raise ResearchIssue("O runtime do pacote está ausente. Extraia uma nova cópia do syfra.")
    descriptor = json.loads((release / "release.json").read_bytes())
    with node.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != descriptor["windowsNodeExecutableSha256"].lower():
            raise ResearchIssue("O runtime do Codex difere do executável Windows do pacote. Extraia uma nova cópia.")
    return str(node)


def agent_executable(provider):
    # Never launch a .cmd or .bat through cmd.exe with model/MCP arguments.
    for folder in os.get_exec_path():
        if not folder or not Path(folder).is_absolute():
            continue
        folder = Path(folder)
        direct = folder / (provider + (".exe" if os.name == "nt" else ""))
        if direct.is_file() and os.access(direct, os.X_OK):
            return [str(direct.resolve())]
        if os.name == "nt" and provider == "codex":
            package = folder / "node_modules/@openai/codex"
            entry = package / "bin/codex.js"
            if entry.is_file():
                return [codex_node(HERE.parent), str(entry)]
    raise ResearchIssue(f"Instale o CLI {provider} para Windows e reabra o syfra após atualizar o PATH.")


def run_agent(config, key, token, manifest, text, url, bearer, native):
    from research.interpreter import (ToolServer, codex_command, claude_command, OFFICIAL_ALGOMAKER_URL,
                                      RESPONSE_SCHEMA)
    provider = config["provider"]
    program = agent_executable(provider)
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "HOME",
               "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "HOMEDRIVE",
               "HOMEPATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(SYFRA_REQUEST_CAPABILITY=bearer, ENABLE_TOOL_SEARCH="false", ENABLE_CLAUDEAI_MCP_SERVERS="false",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    if key:
        env["CODEX_API_KEY" if provider == "codex" else "ANTHROPIC_API_KEY"] = key
    servers = {"syfra": ToolServer(url, ("iniciar_pesquisa", "explorar_mineracao"), "SYFRA_REQUEST_CAPABILITY")}
    if native:
        servers["algomaker_motor"] = ToolServer(url.rsplit("/", 1)[0] + "/algomaker-motor",
                                                ("capacidades", "chip", "destinos_listar"), "SYFRA_REQUEST_CAPABILITY")
    if config["mcpMode"] == "official":
        servers["algomaker"] = ToolServer(OFFICIAL_ALGOMAKER_URL, ("algomaker_comecar",))
    elif config["mcpMode"] == "custom":
        if token:
            env["SYFRA_RESEARCH_MCP_TOKEN"] = token
        servers["research_custom"] = ToolServer(config["mcpUrl"], tuple(config["mcpTools"]),
                                                "SYFRA_RESEARCH_MCP_TOKEN" if token else None)
    with tempfile.TemporaryDirectory(prefix="syfra-agente-") as temp:
        work = Path(temp)
        builder = claude_command if provider == "claude" else codex_command
        args = builder(work, servers, config["model"], INSTRUCTIONS)
        # The shared builders refer to the Linux sandbox's /result mount. On Windows the
        # corresponding schema, MCP config and reply all live in the private request folder.
        files = {"/result/" + name: str(work / name) for name in ("response.schema.json", "reply.json", "mcp.json")}
        args = [files.get(arg, arg) for arg in args]
        if provider == "codex":
            args[:0] = ["--disable", "hooks", "--disable", "unified_exec", "--enable", "skip_host_skill_discovery"]
        if provider == "claude":
            args.extend(["--setting-sources", "", "--settings", '{"disableAllHooks":true}'])
        prompt = json.dumps({"manifesto":manifest, "pedido":text, "destinoSelecionado":"paper",
                             "motorLocal":native}, ensure_ascii=False)
        try:
            reply = subprocess.run(program + args, input=prompt.encode(), cwd=work, env=env,
                                   stdout=subprocess.PIPE if provider == "claude" else subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, timeout=240, check=False)
        except subprocess.TimeoutExpired:
            raise ResearchIssue("O agente excedeu quatro minutos. Confira a conexão e tente novamente.") from None
        if reply.returncode:
            diagnostic = (reply.stderr + (reply.stdout or b"")).lower()
            if any(w in diagnostic for w in (b"authentication", b"unauthorized", b"not logged in", b"401")):
                raise ResearchIssue("Autentique o CLI do agente ou confira a chave em Configurações.")
            if any(w in diagnostic for w in (b"429", b"rate limit", b"usage limit")):
                raise ResearchIssue("O provedor informou limite de uso para o agente selecionado.")
            raise ResearchIssue("O CLI não concluiu a pesquisa. Confira sua versão, o modelo e o acesso ao MCP.")
        try:
            if provider == "claude":
                obj = json.loads(reply.stdout)
                if obj.get("is_error"):
                    raise ValueError()
                result = obj["structured_output"]
            else:
                path = work / "reply.json"
                if path.stat().st_size > 65536:
                    raise ValueError()
                result = json.loads(path.read_bytes())
            if (result["outcome"] not in RESPONSE_SCHEMA["properties"]["outcome"]["enum"]
                    or not isinstance(result["message"], str)):
                raise ValueError()
            return result
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise ResearchIssue("O CLI não devolveu uma resposta estruturada válida.") from None


def interpret(payload, runtime, invoke_agent=run_agent):
    from research.agent_settings import validate_config
    from research import mcp
    from research_profile import capabilities, normalize_profile
    from desktop_motor import DesktopMotor
    if not isinstance(payload, dict) or set(payload) != {"text", "target", "agentConfig", "apiKey", "mcpToken"}:
        raise ResearchIssue("Pedido de pesquisa inválido.")
    if payload["target"] != PAPER:
        raise ResearchIssue("Selecione a carteira Paper para iniciar a pesquisa neste launcher.")
    text = payload["text"]
    if not isinstance(text, str) or not text.strip() or len(text) > 32000:
        raise ResearchIssue("Informe uma tese entre 1 e 32.000 caracteres.")
    destination(text)
    config = validate_config(payload["agentConfig"])
    key, token = payload["apiKey"], payload["mcpToken"]
    if any(not isinstance(s, str) or len(s) > 8192 or (s and not s.isprintable()) for s in (key, token)):
        raise ResearchIssue("Configuração de credenciais do agente inválida.")
    manifest = capabilities()
    from ops.cpu_list import physical_cpus
    limit = min(8, len(physical_cpus()))
    manifest["profileSchema"]["properties"]["factoryCpuCores"]["maximum"] = limit
    manifest["defaults"]["factoryCpuCores"] = min(limit, manifest["defaults"]["factoryCpuCores"])
    from probe import ALLOWED_VERSIONS
    try:
        native = DesktopMotor.available() and version("mm-engine") in ALLOWED_VERSIONS
    except PackageNotFoundError:
        native = False
    prepare = None
    if native:
        sys.path.insert(0, str(runtime / "zustmme" / "factory"))
        try:
            from prepare_research import prepare
        except ImportError:
            # A venv can have the CLI installed while its QuantInsight dependencies are incomplete.
            native = False
    accepted = None
    serial = Lock()

    def explore(*, profile=None, grammar=False, codes=None):
        if type(grammar) is not bool or (codes is not None and (not grammar or not isinstance(codes, list)
                or len(codes) > 32 or not all(isinstance(c, str) and len(c) <= 96 for c in codes))):
            raise ValueError("Consulta de gramática inválida.")
        if grammar:
            if profile is not None or not native:
                raise ValueError("A gramática de indicadores requer o motor instalado e uma consulta independente.")
            from native_entries import grammar as native_grammar
            return native_grammar(codes or [])
        if profile is None:
            return manifest
        if not isinstance(profile, dict):
            raise ValueError("Informe um perfil como objeto.")
        proposed = normalize_profile({**manifest["defaults"], **profile})
        return prepare(proposed) if prepare else {"profile":proposed, "validation":"manifest"}

    def propose(profile, explicit, execution_clause=None):
        nonlocal accepted
        target = destination(text, execution_clause)
        normalized = validate_profile(text, profile, explicit, manifest)
        export = {"kind":"syfra.campaign", "schemaVersion":1, "target":target, "profile":normalized}
        if prepare:
            export.update(prepare(normalized))
        with serial:
            if accepted is not None and export != accepted:
                raise ValueError("Já existe uma proposta para este pedido.")
            accepted = export
        return {"status":"accepted", "receipt":"perfil preparado para revisão local"}

    with mcp.endpoint(manifest["profileSchema"], propose, explore, require_motor=native,
                      motor_factory=DesktopMotor) as (url, bearer):
        reply = invoke_agent(config, key, token, manifest, text, url, bearer, native)
    if reply["outcome"] != "tool_called" or accepted is None:
        # The structured channel is human-readable. Do not echo a leaked credential if a
        # custom MCP accidentally returned it to the model in an error or result.
        note = reply["message"][:2000] if reply["outcome"] in ("clarification", "unsupported") else ""
        for value in (key, token, bearer):
            if value:
                note = note.replace(value, "[oculto]")
        raise ResearchIssue(note or "O agente não registrou uma proposta válida para esta tese.")
    status = "Perfil compilado pelo motor." if prepare else "Minuta validada pelo manifesto. O início exige o motor Windows validado."
    return {"ok":True, "message":status, "campaign_export":accepted}


def main():
    reply = {"ok":False, "message":"Não foi possível interpretar o pedido. Confira o venv, o agente e o MCP."}
    output = os.dup(1)
    try:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            if os.name == "nt":
                from windows_job import own_process_tree
                own_process_tree()
            runtime = HERE.parent / "runtime"
            load_runtime(runtime)
            raw = sys.stdin.buffer.read(262145)
            if len(raw) > 262144:
                raise ResearchIssue("Pedido grande demais.")
            reply = interpret(json.loads(raw.decode("utf-8-sig")), runtime)
    except (ValueError, FileNotFoundError) as exc:
        reply["message"] = str(exc)[:2000]
    except ImportError:
        reply["message"] = "Confira a instalação do venv e as dependências do motor e da QuantInsight."
    finally:
        with os.fdopen(output, "wb") as stream:
            stream.write(json.dumps(reply, ensure_ascii=True, allow_nan=False).encode("ascii")+b"\n")


if __name__ == "__main__":
    main()
