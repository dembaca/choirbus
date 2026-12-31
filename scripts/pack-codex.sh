#!/usr/bin/env bash
# Stage a local Codex marketplace from a committed Choirbus tree.
set -euo pipefail

if [[ $# != 2 ]]; then
  echo "usage: scripts/pack-codex.sh <commit> <empty out dir>" >&2
  exit 2
fi

repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
commit=$(git -C "$repo" rev-parse --verify --end-of-options "$1^{commit}")
out=$2
if [[ -L $out ]] || [[ -e $out && ( ! -d $out || -n $(ls -A -- "$out") ) ]]; then
  echo "pack-codex: name a new or empty output directory" >&2
  exit 2
fi
mkdir -p -- "$out"

git -C "$repo" archive --format=tar --prefix=plugins/choirbus/ "$commit" -- \
  LICENSE .codex-plugin/plugin.json codex skills/choirbus cli \
  mcp/pyproject.toml mcp/uv.lock mcp/README.md mcp/src/choirbus |
  tar -x -C "$out"
git -C "$repo" archive --format=tar "$commit" -- .agents/plugins/marketplace.json |
  tar -x -C "$out"
