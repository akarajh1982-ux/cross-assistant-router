#!/bin/sh
CDPATH='' cd -P -- "$(dirname "$0")" || exit 2
python3 -I -B chat.py
printf '\nPress Enter to close. '
read -r _
