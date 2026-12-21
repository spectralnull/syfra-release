#!/usr/bin/env bash
# Executado dentro da VM Debian do kit, pelo mesmo usuário que executará o painel.
set -Eeuo pipefail
umask 077
fail() { printf 'Instalação do syfra: %s\n' "$*" >&2; exit 1; }
kit=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
payload="$kit/payload"
runtime="$HOME/.local/share/syfra-mac"
private="$HOME/.local/state/syfra-mac"
node_name=node-v22.22.1-linux-x64
tools="$runtime/bin"
node_dir="$runtime/$node_name"
engine="$runtime/motor-0.0.219"
syfra="$payload/syfra"
worker="$payload/zustmme"
qi="$payload/quantinsight"
wheel="$payload/wheels/mm_engine-0.0.219-cp311-cp311-manylinux_2_35_x86_64.whl"
mode=${1:-install}
case "$mode" in install|codex|claude) ;; *) fail 'Uso: guest-install.sh [install|codex|claude]' ;; esac

[[ $EUID != 0 && $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail 'Use o usuário da VM Linux x86_64.'
[[ -f /etc/debian_version && $(cat /etc/debian_version) == 12.* ]] || fail 'Este kit exige Debian 12.'
[[ $(cat /proc/1/comm) == systemd ]] || fail 'O guest precisa do systemd como PID 1.'
cpu_flags=$(awk '/^flags[[:space:]]*:/{print $0; exit}' /proc/cpuinfo)
# Os wheels Linux do NumPy a partir da versão 2.4 usam a baseline x86-64-v2.
for flag in pni ssse3 sse4_1 sse4_2 popcnt cx16 lahf_lm; do
    [[ " $cpu_flags " == *" $flag "* ]] || fail "CPU virtual sem $flag. Use o modelo padrão do Lima/QEMU para x86_64."
done
[[ $kit == "$HOME/syfra-kit" && $HOME =~ ^/[a-zA-Z0-9_.:/-]+$ ]] || fail 'A instalação do guest deve estar em ~/syfra-kit.'
mkdir -p "$tools" "$private"
chmod 700 "$private"
exec 9>"$private/install.lock"
flock 9
export PATH="$tools:$node_dir/bin:/usr/local/bin:/usr/bin:/bin"

# O isolamento do /pesquisa monta o ELF e seus auxiliares em um filesystem separado.
# Usar o lançador JS de um pacote npm aqui faria o login funcionar e o /pesquisa falhar.
install_agent() {
    local agent=$1 package native
    case "$agent" in
        codex) package=@openai/codex@0.169.0-linux-x64 ;;
        claude) package=@anthropic-ai/claude-code-linux-x64@2.1.337 ;;
    esac
    npm install --prefix "$runtime/agent-$agent" --no-audit --no-fund --ignore-scripts --save-exact "$package"
    native=$(/usr/bin/python3 - "$runtime/agent-$agent/node_modules" "$agent" <<'PY'
import sys
from pathlib import Path
root, agent = Path(sys.argv[1]), sys.argv[2]
found = set()
for p in root.rglob(agent + "*"):
    if p.name in (agent, agent + ".exe") and p.is_file():
        with p.open("rb") as f:
            if f.read(4) == b"\x7fELF":
                found.add(p.resolve())
if len(found) != 1:
    raise SystemExit(f"Esperado um executável Linux nativo de {agent}; encontrados {len(found)}.")
print(found.pop())
PY
)
    chmod u+x "$native"
    ln -sfn "$native" "$tools/$agent"
    "$tools/$agent" --version
    if [[ $agent == codex ]]; then
        bwrap --unshare-all --share-net --die-with-parent --proc /proc --dev /dev --tmpfs /tmp \
            --ro-bind "$native" /codex -- /codex --version
    fi
}

if [[ $mode != install ]]; then
    [[ -x $node_dir/bin/npm ]] || fail 'Instale primeiro o ambiente principal.'
    install_agent "$mode"
    exit
fi

for file in "$wheel" "$syfra/package-lock.json" "$syfra/vite.config.ts" "$worker/ops/control.py" \
    "$worker/ops/start-worker.sh" "$worker/factory/test_sma_research.py" "$qi/pyproject.toml" \
    "$qi/src/quantinsight/structure_flow/bybit_factory.py" "$kit/guest-gateway.mjs"; do
    [[ -f $file ]] || fail "Arquivo ausente no kit: $file"
done
printf '%s  %s\n' f8e0519c2ba9680b9617b879ac5584c63b6a7a20580a229915ccf034520be603 "$wheel" |
    sha256sum --check --status || fail 'O wheel Linux do AlgoMaker não passou na verificação de integridade.'
sudo apt-get update -q
sudo env DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends \
    ca-certificates curl xz-utils python3.11 python3.11-venv bubblewrap git dbus-user-session \
    libgomp1 libatomic1
# A sessão Lima abre e fecha processos SSH curtos; o gerenciador do usuário supervisiona a campanha.
sudo loginctl enable-linger "$(id -un)"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$UID}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
for ((i=0; i<20; i++)); do
    [[ -S $XDG_RUNTIME_DIR/bus ]] && break
    sleep 1
done
systemctl --user show-environment >/dev/null || fail 'O systemd do usuário não está disponível na sessão da VM.'
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
if [[ ! -x $node_dir/bin/node ]]; then
    archive="$tmp/$node_name.tar.xz"
    curl --fail --silent --show-error --location --retry 3 --proto '=https' \
        "https://nodejs.org/dist/v22.22.1/$node_name.tar.xz" -o "$archive"
    printf '%s  %s\n' 9a6bc82f9b491279147219f6a18add1e18424dce90d41d2a5fcd69d4924ba3aa "$archive" |
        sha256sum --check --status || fail 'O download do Node.js não passou na verificação de integridade.'
    tar -xJf "$archive" -C "$tmp"
    mv "$tmp/$node_name" "$node_dir"
fi
[[ $(node --version) == v22.22.1 ]] || fail 'Versão inesperada do Node.js.'
/usr/bin/python3.11 -m venv "$engine"
py="$engine/bin/python"
"$py" -m pip install --disable-pip-version-check "$wheel" "$qi" -r "$worker/ops/requirements-occ.txt"
"$py" -m pip check
[[ -x $engine/bin/mm-engine ]] || fail 'Executável do MCP AlgoMaker ausente no ambiente Python.'
export QUANTINSIGHT_ROOT="$qi" ALGOMAKER_PYTHON="$py"
PYTHONPATH="$worker:$qi/src" "$py" -B - <<'PY'
from importlib.metadata import version
from mm_engine.strategy.evaluator import evaluate_strategy
from quantinsight.structure_flow import bybit_factory, bybit_history
import plotly, sma_crossover
from quantinsight.strategies.open_close_cross_ema.algomaker import register_indicator
assert register_indicator() == "QI_OCC_EMA"
assert version("mm-engine") == "0.0.219"
PY
install_agent codex
(
    cd "$syfra"
    npm ci --include=dev --no-audit --no-fund
    # O frontend compilado pode vir no bundle. O servidor Preview carrega as mesmas pontes de API.
    if [[ ! -f dist/index.html ]]; then ./node_modules/.bin/vite build; fi
)
chmod u+x "$worker/ops/start-worker.sh"
mkdir -p "$private/campaigns" "$private/live" "$HOME/.config/syfra-mac" "$HOME/.config/systemd/user"
env_file="$HOME/.config/syfra-mac/runtime.env"
cat >"$tmp/runtime.env" <<EOF
ALGOMAKER_PYTHON=$py
QI_EXTRA_PACKAGES=$("$py" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
QUANTINSIGHT_ROOT=$qi
ZUSTMME_PROJECTS_DIR=$payload
SYFRA_STRATEGY_RUNTIME_DIR=$worker
SYFRA_STRATEGY_STATE_DIR=$private/campaigns
SYFRA_EXECUTION_DIR=$private/live
SYFRA_EXECUTION_PYTHON=$py
SYFRA_CAMPAIGN_SCOPE=paper
PATH=$tools:$node_dir/bin:$engine/bin:/usr/local/bin:/usr/bin:/bin
OPENBLAS_NUM_THREADS=1
OMP_NUM_THREADS=1
EOF
install -m 600 "$tmp/runtime.env" "$env_file"
units="$HOME/.config/systemd/user"
cat >"$units/syfra-mac-backend.service" <<EOF
[Unit]
Description=syfra Paper · backend local
[Service]
WorkingDirectory=$syfra
EnvironmentFile=$env_file
EnvironmentFile=-%h/.config/syfra-mac/research.env
ExecStart=$node_dir/bin/node $syfra/node_modules/vite/bin/vite.js preview --host 127.0.0.1 --port 5173 --strictPort
Restart=on-failure
RestartSec=3
UMask=0077
EOF
cat >"$units/syfra-mac-gateway.service" <<EOF
[Unit]
Description=syfra Paper · acesso local
Requires=syfra-mac-backend.service
After=syfra-mac-backend.service
[Service]
ExecStart=$node_dir/bin/node $kit/guest-gateway.mjs --dist $syfra/dist --ticket-file $private/ticket
Restart=on-failure
RestartSec=3
UMask=0077
EOF
systemctl --user daemon-reload
printf '%s\n' 'Ambiente Paper instalado. Configure sua licença em Settings → AlgoMaker.' \
  "Para autenticar seu Codex no guest: $tools/codex login --device-auth" \
  'Para instalar o Claude Code no guest: bash ~/syfra-kit/guest-install.sh claude'
