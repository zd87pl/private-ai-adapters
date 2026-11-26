#!/usr/bin/env bash
# pip and `uv pip install` must each refuse the answering engine's ready file when the
# requirement names another hash than the file has, and install it when it names the right one.
#
#   bash tests/answers_install_refusal.sh [PYTHON]
#
# PYTHON is an interpreter that can import this package (default: python). It says which file
# the list of measured models names for this platform, and the virtual environments are made
# from it. uv must be on the PATH. The script needs a connection: it fetches the engine's file,
# about 30 MB, a few times. It works in a temporary folder and leaves nothing behind.
#
# Each installer is tried three times, with the arguments `wdva gate setup` gives it:
#   1. a fresh environment, one digit of the hash changed: it must fail and install nothing;
#   2. the same environment, the right hash: it must install the engine;
#   3. another fresh environment, the changed hash again, now that the installer's own cache
#      holds the file: it must fail and install nothing.
set -euo pipefail

python=${1:-python}
export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1

requirement=$("$python" -c "
from wdva.gate import enginesetup
wanted = enginesetup.package()
print('' if wanted is None else wanted.requirement)")
if [ -z "$requirement" ]; then
    echo "FAILED: the list names no ready file of the engine for this platform" >&2
    exit 1
fi
if ! command -v uv >/dev/null; then
    echo "FAILED: uv is not on the PATH" >&2
    exit 1
fi

# One digit changed: the last of the 64.
if [ "${requirement: -1}" = "0" ]; then digit=1; else digit=0; fi
changed="${requirement%?}${digit}"
echo "the requirement: $requirement"
echo "one digit changed: ...${changed: -12}"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failures=0

has_engine() {
    "$1" -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('llama_cpp') is None)"
}

# expect WHAT NAME ENVIRONMENT COMMAND...: run the command and hold the result against WHAT.
expect() {
    local what=$1 name=$2 environment=$3 status=0
    shift 3
    "$@" >"$work/output.txt" 2>&1 || status=$?
    local there=no
    if has_engine "$environment/bin/python"; then there=yes; fi
    if [ "$what" = refuse ] && [ "$status" -ne 0 ] && [ "$there" = no ]; then
        echo "ok: $name: refused (exit status $status), nothing installed"
        grep -i -m 3 "hash" "$work/output.txt" | sed 's/^/    | /' || true
    elif [ "$what" = install ] && [ "$status" -eq 0 ] && [ "$there" = yes ]; then
        echo "ok: $name: installed"
    else
        echo "FAILED: $name: expected to $what; exit status $status, engine installed: $there" >&2
        sed 's/^/    | /' "$work/output.txt" >&2
        failures=$((failures + 1))
    fi
}

"$python" -m venv "$work/pip-1"
"$python" -m venv "$work/pip-2"
expect refuse "pip, a changed hash" "$work/pip-1" \
    "$work/pip-1/bin/python" -m pip install --no-deps "$changed"
expect install "pip, the right hash" "$work/pip-1" \
    "$work/pip-1/bin/python" -m pip install --no-deps "$requirement"
expect refuse "pip, a changed hash with the file in pip's cache" "$work/pip-2" \
    "$work/pip-2/bin/python" -m pip install --no-deps "$changed"

uv venv --quiet --python "$python" "$work/uv-1"
uv venv --quiet --python "$python" "$work/uv-2"
expect refuse "uv pip install, a changed hash" "$work/uv-1" \
    uv pip install --python "$work/uv-1/bin/python" --no-deps "$changed"
expect install "uv pip install, the right hash" "$work/uv-1" \
    uv pip install --python "$work/uv-1/bin/python" --no-deps "$requirement"
expect refuse "uv pip install, a changed hash with the file in uv's cache" "$work/uv-2" \
    uv pip install --python "$work/uv-2/bin/python" --no-deps "$changed"

if [ "$failures" -ne 0 ]; then
    echo "FAILED: $failures of 6 did not go as expected" >&2
    exit 1
fi
echo "PASSED: both installers refuse the engine's file under a changed hash and install it under the right one"
