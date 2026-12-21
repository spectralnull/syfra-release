#!/usr/bin/env bash
# The private workspace and the public monorepo have the same sibling layout.
set -euo pipefail
workspace="$(cd -- "$(dirname -- "$0")/../.." && pwd -P)"
if [[ -f "$workspace/VERSION" && -x "$workspace/scripts/publish-release.sh" ]]; then
  exec "$workspace/scripts/publish-release.sh" "$@"
fi
release="$workspace/syfra-release"
if [[ ! -x "$release/scripts/publish-release.sh" ]]; then
  echo "Mantenha o checkout syfra-release junto dos cinco projetos." >&2
  exit 1
fi
patterns="$workspace/syfra/.state/syfra-release-deny.txt"
if [[ -f "$patterns" && -z "${SYFRA_RELEASE_DENY_FILE:-}" ]]; then
  export SYFRA_RELEASE_DENY_FILE="$patterns"
fi
exec "$release/scripts/publish-release.sh" --sync-from "$workspace" "$@"
