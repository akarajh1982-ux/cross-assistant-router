#!/bin/sh
CDPATH='' cd -P -- "$(dirname "$0")" || exit 2
exec python3 -I -B web.py
