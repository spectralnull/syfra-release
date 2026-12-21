#!/bin/bash
# Compatible with the system Bash on macOS.
set -euo pipefail
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $(uname -s) == Darwin ]] || fail 'Este iniciador deve ser aberto no macOS.'
kit=$(cd -P -- "$(dirname -- "$0")" && pwd)
cd -- "$kit"
name=syfra-paper-0219
command -v limactl >/dev/null && command -v qemu-system-x86_64 >/dev/null ||
    fail 'Instale os pré-requisitos indicados em LEIA-ME.md e abra novamente.'
[[ -f SHA256SUMS ]] || fail 'Extraia o ZIP inteiro antes de abrir o syfra.'
shasum -a 256 --check --status SHA256SUMS || fail 'O conteúdo diverge do manifesto. Extraia o ZIP novamente.'

instances=$(limactl list --format '{{.Name}}')
if ! grep -Fxq "$name" <<<"$instances"; then
    printf 'Preparando a máquina Paper local. O primeiro download pode demorar.\n'
    limactl start --tty=false --name="$name" "$kit/syfra.yaml"
else
    limactl start --tty=false "$name"
fi
guest() { limactl shell --workdir=/ "$name" "$@"; }
identity=$(guest cat /etc/syfra-paper-instance)
[[ $identity == "$name" ]] || fail 'Esta instância Lima pertence a outra instalação.'
release=$(shasum -a 256 SHA256SUMS | cut -d ' ' -f 1)
installed=$(guest bash -c 'p="$HOME/syfra-kit/SHA256SUMS"; if test -f "$p"; then sha256sum "$p" | cut -d " " -f 1; fi')
if [[ -n $installed && $installed != "$release" ]]; then
    fail 'Esta VM contém outra versão do syfra. Abra o iniciador daquela versão para acessar suas campanhas.'
fi
if [[ -z $installed ]]; then
    printf 'Copiando e verificando o kit dentro da VM…\n'
    # Transfer exactly the release manifest, even when the Finder adds local files.
    { printf 'SHA256SUMS\n'; cut -c 67- SHA256SUMS; } |
        COPYFILE_DISABLE=1 tar -cf - -T - |
        guest bash -c '
            set -eu
            umask 077
            stage=$(mktemp -d "$HOME/.syfra-kit.XXXXXXXX")
            trap '\''rm -rf -- "$stage"'\'' EXIT
            tar -xf - -C "$stage"
            (cd "$stage" && sha256sum --check --status SHA256SUMS)
            mv -T "$stage" "$HOME/syfra-kit"
        '
fi
guest bash -c '
    set -eu
    umask 077
    private="$HOME/.local/state/syfra-mac"
    mkdir -p "$private"
    chmod 700 "$private"
    exec 8>"$private/first-start.lock"
    flock 8
    if ! test -f "$private/install-complete" || ! test -x "$HOME/.local/share/syfra-mac/bin/codex"; then
        bash "$HOME/syfra-kit/guest-install.sh"
        touch "$private/install-complete"
    fi
'
guest bash -c 'bash "$HOME/syfra-kit/guest-start.sh"'
# A one-use browser ticket and a proof of which guest is listening on the Mac port.
# Only the public challenge is sent until the authenticated guest answers it.
values=$(guest python3 -c '
import hashlib, hmac, os, secrets, tempfile
from pathlib import Path
p = Path.home() / ".local/state/syfra-mac"
os.umask(0o077)
def secret_file(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=p, delete=False) as f:
        f.write(value)
    os.replace(f.name, path)
identity = p / "instance-id"
if not identity.exists():
    secret_file(identity, secrets.token_hex(32))
ticket = secrets.token_hex(32)
secret_file(p / "ticket", ticket)
challenge = secrets.token_hex(32)
proof = hmac.new(identity.read_bytes(), challenge.encode(), hashlib.sha256).hexdigest()
print(challenge, proof, ticket)
')
IFS=' ' read -r nonce proof ticket <<<"$values"
for field in "$nonce" "$proof" "$ticket"; do
    [[ $field =~ ^[0-9a-f]{64}$ ]] || fail 'Resposta inválida na abertura da sessão local.'
done
origin=http://127.0.0.1:18473
for ((i=0; i<60; i++)); do
    actual=$(curl --noproxy '*' -fsS --max-time 2 "$origin/healthz?nonce=$nonce" 2>/dev/null) || actual=
    if [[ $actual == "$proof" ]]; then
        open "$origin/connect#$ticket"
        printf 'syfra aberto no navegador. Factory e Monitor ficam disponíveis em Research → Actions.\n'
        exit 0
    fi
    sleep 1
done
fail 'A porta 18473 no Mac não respondeu com a identidade desta VM. Verifique o encaminhamento Lima e tente novamente.'
