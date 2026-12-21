#!/usr/bin/env bash
# Explicit deployment steps for an authorized window. Never modifies the executor.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
action=${1:?preflight, install, start, status, logs, stop or rollback}
key=${2:?binding digest}
[[ "$key" =~ ^[a-f0-9]{64}$ ]] || exit 2
unit="syfra-observe@$key.service"
config=".state/strategy-observe/$key.enabled"
case "$action" in
    preflight|install)
        /usr/bin/python3 -B -m execution.observe --binding "$key" --runtime "${3:?runtime}" --live "${4:?ledger directory}" --target "${5:?venue/environment/account}" "--$action"
        loginctl show-user "$(id -u)" --property=Linger
        if [[ "$action" == install ]]; then
            mkdir -p "$HOME/.config/systemd/user"
            install -m 600 execution/systemd/syfra-observe@.service "$HOME/.config/systemd/user/"
            systemctl --user daemon-reload
        fi ;;
    start) test -f "$config" && systemctl --user enable --now "$unit" ;;
    status) systemctl --user show "$unit" -p ActiveState -p SubState -p NRestarts -p UnitFileState ;;
    logs) journalctl --user -u "$unit" -n 200 -o cat --no-pager | grep -E '^\{"at":[0-9]+,"authorization":"none","errors":[0-9]+,"state":"[A-Za-z0-9_-]+"\}$' ;;
    stop) systemctl --user stop "$unit" ;;
    rollback)
        systemctl --user disable --now "$unit"
        mv -n "$config" "$config.disabled.$(date +%s)" ;;
    *) exit 2 ;;
esac
