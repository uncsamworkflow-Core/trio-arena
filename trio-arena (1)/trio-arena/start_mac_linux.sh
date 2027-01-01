#!/bin/sh
cd "$(dirname "$0")" || exit 1
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt; } || { echo "Python 3.11 or newer is needed"; exit 1; }
exec .venv/bin/python -m arena "$@"
