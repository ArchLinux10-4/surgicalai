#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP="$ROOT/desktop"
if ! node -e "const [a,b]=process.version.slice(1).split('.').map(Number); process.exit(a>22||(a===22&&b>=12)?0:1)"; then
  echo "Node 22.12+ required (found $(node -v))"
  exit 1
fi
if [[ ! -d "$DESKTOP/node_modules/electron" ]]; then
  (cd "$DESKTOP" && npm install)
fi
cd "$DESKTOP" && npm start