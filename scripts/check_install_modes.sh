#!/usr/bin/env bash
# Install-mode gate. Runs `nvrn --version` and `nvrn --help` as a uvx tool run,
# as an installed uv tool and as a project dependency, and fails unless every mode prints the same
# output with the same exit code. The tool install goes to throwaway directories.
set -euo pipefail

cd "$(dirname "$0")/.."
src="$PWD"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export COLUMNS=100 NO_COLOR=1 TERM=dumb  # help layout must not depend on the runner's terminal
export UV_TOOL_DIR="$tmp/tools" UV_TOOL_BIN_DIR="$tmp/bin"

uv tool install --quiet "$src"
mkdir "$tmp/project"
(cd "$tmp/project" && uv init --quiet --bare --name probe && uv add --quiet "nuvaryn @ file://$src")

record() {  # mode, then the command: writes "<exit code>\n<output>" per argument set
  local mode="$1"
  shift
  for args in --version --help; do
    set +e
    out="$("$@" "$args" 2>&1)"
    code=$?
    set -e
    printf '%s\n%s\n' "$code" "$out" > "$tmp/$mode$args"
  done
}

record uvx uvx --quiet --from "$src" nvrn
record tool "$tmp/bin/nvrn"
record project uv run --quiet --project "$tmp/project" nvrn

status=0
for args in --version --help; do
  for mode in tool project; do
    if ! diff -u "$tmp/uvx$args" "$tmp/$mode$args"; then
      echo "nvrn $args differs between uvx and $mode" >&2
      status=1
    fi
  done
  [[ "$(head -1 "$tmp/uvx$args")" == 0 ]] || { echo "nvrn $args exited non-zero" >&2; status=1; }
done
exit "$status"
