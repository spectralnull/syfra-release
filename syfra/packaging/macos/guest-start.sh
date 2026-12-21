#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
private="$HOME/.local/state/syfra-mac"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$UID}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
fail() { printf 'Inicialização do syfra: %s\n' "$*" >&2; exit 1; }
[[ -r "$HOME/.config/syfra-mac/runtime.env" ]] || fail 'Execute guest-install.sh dentro da VM.'
[[ -d $private && ! -L $private && -O $private && $(stat -c '%a' "$private") == 700 ]] ||
    fail 'Permissões inválidas no estado privado da VM.'
systemctl --user start syfra-mac-gateway.service
# Sob emulação, importar os módulos do motor e o primeiro lookup de escopo podem demorar.
for ((i=0; i<60; i++)); do
    if curl --noproxy '*' --silent --fail --max-time 3 http://127.0.0.1:18473/connect >/dev/null &&
       curl --noproxy '*' --silent --fail --max-time 20 -H 'X-Syfra-Campaign-Scope: paper' \
         http://127.0.0.1:5173/api/strategies/control |
         /usr/bin/python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("available") is True else 1)' 2>/dev/null; then
        echo 'Painel e controle de campanhas Paper prontos.'
        exit 0
    fi
    if systemctl --user is-failed --quiet syfra-mac-backend.service ||
       systemctl --user is-failed --quiet syfra-mac-gateway.service; then break; fi
    sleep 1
done
fail 'Verifique o backend Paper com journalctl --user -u syfra-mac-backend -u syfra-mac-gateway -n 40.'
