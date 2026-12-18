#!/usr/bin/env bash
# License gate. Installs the core package and every extra
# into throwaway venvs and fails on any license outside the allow list. Dev tools are not shipped
# and are not checked here.
set -euo pipefail

cd "$(dirname "$0")/.."
ALLOW="MIT;BSD;Apache;ISC;Python Software Foundation;PSF;Unlicense;MPL-2.0;Mozilla Public License 2.0"
# pip-licenses and its own dependencies are tooling, not part of the shipped closure.
IGNORE=(pip-licenses prettytable wcwidth tomli nuvaryn)
ENVS=("" postgres openai anthropic google telemetry "postgres,openai,anthropic,google,telemetry")
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

status=0
for extra in "${ENVS[@]}"; do
  name="${extra:-core}"
  spec="."
  [[ -n "$extra" ]] && spec=".[${extra}]"
  venv="$tmp/${name//,/_}"
  uv venv -q "$venv"
  py="$venv/bin/python"
  [[ -x "$py" ]] || py="$venv/Scripts/python.exe"
  uv pip install -q --python "$py" "$spec" "pip-licenses==6.0.2"
  echo "== $name"
  if ! "$py" -m piplicenses --from=mixed --partial-match --allow-only="$ALLOW" \
      --ignore-packages "${IGNORE[@]}" >"$tmp/out.txt" 2>&1; then
    cat "$tmp/out.txt"
    status=1
  fi
done
exit "$status"
