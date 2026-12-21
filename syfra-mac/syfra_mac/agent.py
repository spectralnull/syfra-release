"""Start a native CLI using only an isolated home and the current research capability."""
import json
import os
from pathlib import Path
import platform
import shutil

from research.agent_settings import auth_file
from research.journal import ResearchError

SEATBELT = Path("/usr/bin/sandbox-exec")


def executable(provider):
    if provider not in ("codex", "claude") or not (found := shutil.which(provider)):
        return None
    path = Path(found).resolve()
    if path.suffix == ".js" and provider == "codex":
        arch = "aarch64" if platform.machine() == "arm64" else "x86_64"
        triple = arch + "-apple-darwin"
        package = "codex-darwin-" + ("arm64" if arch == "aarch64" else "x64")
        vendor = Path("vendor") / triple / "codex/codex"
        path = next((file for file in (path.parents[1] / vendor,
                    path.parents[1] / "node_modules/@openai" / package / vendor,
                    path.parents[2] / package / vendor) if file.is_file()), path)
    if not os.access(path, os.X_OK):
        return None
    with path.open("rb") as f:
        if f.read(4).hex() not in ("cffaedfe", "cafebabe", "cafebabf"):
            return None
    return path


def sandbox(provider, temp, env):
    binary = executable(provider)
    if not binary or not SEATBELT.is_file():
        raise ResearchError("Verifique o CLI nativo e o sandbox-exec do macOS para usar /pesquisa.", 503)
    work = temp.resolve()
    home = work / "home"
    profile = home / ("." + provider)
    profile.mkdir(parents=True, mode=0o700)
    env.pop("SSL_CERT_FILE", None)
    env.update(HOME=str(home), TMPDIR=str(work), PATH="/usr/bin:/bin", LANG="en_US.UTF-8")
    if provider == "codex":
        env["CODEX_HOME"] = str(profile)
    else:
        env.update(CLAUDE_CONFIG_DIR=str(profile), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                   ENABLE_CLAUDEAI_MCP_SERVERS="false", ENABLE_TOOL_SEARCH="false")
    key = os.environ.get("SYFRA_RESEARCH_" + provider.upper() + "_API_KEY")
    oauth = os.environ.get("SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN") if provider == "claude" else None
    if key:
        env["CODEX_API_KEY" if provider == "codex" else "ANTHROPIC_API_KEY"] = key
    elif oauth:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth
    else:
        auth = auth_file(provider)
        if not auth.is_file() or auth.is_symlink() or auth.stat().st_uid != os.getuid():
            raise ResearchError("Autentique o agente no perfil de pesquisa do Syfra.", 503)
        dest = profile / auth.name
        shutil.copyfile(auth, dest)
        dest.chmod(0o600)
    # No path to the account store, real home, shell, SSH keys or the rest of the CLI installation.
    paths = [binary]
    if provider == "codex":
        paths.extend(binary.with_name(name) for name in ("codex-code-mode-host", "codex-exec"))
    literals = " ".join("(literal " + json.dumps(str(p), ensure_ascii=False) + ")" for p in paths)
    rules = """(version 1)
(deny default)
(allow sysctl-read process-fork mach-lookup network-outbound)
(allow file-read-metadata)
(allow file-read* (subpath "/System") (subpath "/usr/lib") (subpath "/usr/share")
 (subpath "/private/etc") (subpath "/Library/Preferences") (subpath "/private/var/db/timezone")
 (subpath "/dev") (subpath "/private/var/run/resolv.conf"))
(allow file-write* (literal "/dev/null") (literal "/dev/tty"))
(allow file-read* file-write* (subpath (param "WORK")))
(allow file-read* process-exec """ + literals + ")"
    return [str(SEATBELT), "-D", "WORK=" + str(work), "-p", rules, str(binary)]
