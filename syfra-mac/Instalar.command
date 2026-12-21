#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ "$(uname -s)" != Darwin || "$EUID" == 0 ]]; then
    echo "Abra o instalador com seu usuário no macOS 13 ou superior." >&2
    exit 1
fi
if ! command -v python3.11 >/dev/null || ! command -v node >/dev/null; then
    echo "Instale Python 3.11 e Node.js 22.12 ou superior. Com Homebrew, use brew install python@3.11 node." >&2
    exit 1
fi
if ! /usr/bin/xcrun --find swiftc >/dev/null 2>&1; then
    echo "Instale as Command Line Tools com xcode-select --install e tente novamente." >&2
    exit 1
fi
exec python3.11 -I -B tools/install.py "$@"
