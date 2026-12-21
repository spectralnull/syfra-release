#!/bin/bash
set -euo pipefail
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
[[ "$(uname -s)" == Darwin && "$EUID" != 0 ]] || exit 1
support="$HOME/Library/Application Support/Syfra"
export CODEX_HOME="$support/agents/codex"
if ! command -v codex >/dev/null; then
    echo "Instale o Codex CLI nativo com brew install --cask codex e abra esta opção novamente." >&2
    exit 1
fi
mkdir -p "$CODEX_HOME" "$support/bin"
chmod 700 "$CODEX_HOME" "$support/bin"
ln -sf "$(command -v codex)" "$support/bin/codex"
exec codex -c 'cli_auth_credentials_store="file"' login
