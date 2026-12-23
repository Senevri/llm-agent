#!/bin/bash

ALL_PATHS="$(pwd)"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

cd "$SCRIPT_DIR" || exit 1

ALLOWED_PATHS="$ALL_PATHS" \
    "$SCRIPT_DIR/.venv/bin/python" \
    "$SCRIPT_DIR/agent/llm_repl.py" "$@"