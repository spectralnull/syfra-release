"""Windows transport for the shared CLI contracts. Keep the prompt and MCP scopes from Syfra."""
import json
import os
from pathlib import Path
import subprocess
from codex_session import workspace


def missing_component(provider):
    """Check the same signed installation layout for Settings and research."""
    tools = Path(os.environ["PROGRAMFILES"]) / "Syfra" / "tools"
    names = [provider + ".exe"]
    if provider == "codex":
        names.append("codex-code-mode-host.exe")
    for name in names:
        candidate = tools / name
        if not candidate.is_file() or candidate.resolve() != candidate:
            return name
    return None


def interpret_with(settings, manifest, row, url, bearer):
    from research.interpreter import (INSTRUCTIONS, RESPONSE_SCHEMA, agent_prompt,
                                      codex_command, claude_command, tool_servers)
    from research.journal import ResearchError
    provider = settings["provider"]
    if provider not in ("codex","claude"):
        raise ResearchError("Agente incompatível.")
    exe = Path(os.environ["PROGRAMFILES"]) / "Syfra" / "tools" / (provider+".exe")
    missing = missing_component(provider)
    if missing:
        if provider == "codex":
            raise ResearchError(f"Componente do Codex ausente ou inválido ({missing}). "
                                "Repare a instalação pelo install-codex.ps1 do Syfra Windows.", 503)
        raise ResearchError("Instale o CLI nativo claude.exe em Program Files\\Syfra\\tools.", 503)
    with workspace(Path(os.environ["SYFRA_HOME"]), provider) as (folder, credentials):
        tmp = str(folder)
        env = {k: v for k,v in os.environ.items() if k.upper() in {
            "PATH","SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","PROGRAMFILES","PROGRAMDATA","LANG"}}
        env.update({k:tmp for k in ("USERPROFILE","APPDATA","LOCALAPPDATA","TEMP","TMP","HOME")})
        env.update(SYFRA_REQUEST_CAPABILITY=bearer, ENABLE_TOOL_SEARCH="false", ENABLE_CLAUDEAI_MCP_SERVERS="false",
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        env.update(credentials)
        servers = tool_servers(settings, url, env)
        builder = codex_command if provider == "codex" else claude_command
        args = builder(folder,servers,settings["model"],INSTRUCTIONS)
        replace = {"/result/"+name:str(folder/name) for name in ("response.schema.json","reply.json","mcp.json")}
        args = [replace.get(a,a) for a in args]
        if provider == "codex":
            args[:0] = ["--disable","hooks","--disable","unified_exec","--enable","skip_host_skill_discovery"]
            if "CODEX_HOME" in credentials:
                args[:0] = ["-c", 'cli_auth_credentials_store="file"', "-c", 'forced_login_method="chatgpt"']
        else:
            args.extend(["--setting-sources","","--settings",'{"disableAllHooks":true}'])
        try:
            proc = subprocess.run([str(exe),*args],env=env,cwd=folder,timeout=120,check=True,
                input=agent_prompt(manifest,row).encode(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
            output = json.loads(proc.stdout)["structured_output"] if provider=="claude" else json.loads((folder/"reply.json").read_bytes())
            if output["outcome"] in RESPONSE_SCHEMA["properties"]["outcome"]["enum"] and isinstance(output["message"],str):
                return output
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        raise ResearchError("Falha do CLI ou resposta estruturada inválida. Confira versão, acesso e MCP.",503)
