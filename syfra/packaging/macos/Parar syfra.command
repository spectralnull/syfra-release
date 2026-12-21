#!/bin/bash
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
[[ $(uname -s) == Darwin ]] || { echo 'Use este comando no macOS.' >&2; exit 1; }
name=syfra-paper-0219
if ! limactl list --format '{{.Name}} {{.Status}}' | grep -Fxq "$name Running"; then
    echo 'A máquina Paper está parada.'
    exit 0
fi
marker=$(limactl shell --workdir=/ "$name" cat /etc/syfra-paper-instance)
[[ $marker == "$name" ]] || { echo 'Esta VM pertence a outra instalação.' >&2; exit 1; }
printf 'Desligar o syfra local? Factory e Monitor serão interrompidos. [s/N] '
read -r answer
case "$answer" in s|S|sim) limactl stop "$name" ;; *) echo 'O syfra continua ligado.' ;; esac
