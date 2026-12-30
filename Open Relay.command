#!/bin/sh
PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin
export PATH
CDPATH='' cd -P -- "$(dirname "$0")" || exit 2

for python in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3
do
    if [ -x "$python" ] && "$python" -I -B -S -c 'import sys; sys.exit(sys.version_info < (3, 9))'
    then
        exec "$python" -I -B -S relay.py
    fi
done
printf '%s\n' 'Assistant Relay requires Python 3.9 or newer. See RELAY.md for setup.'
exit 2
