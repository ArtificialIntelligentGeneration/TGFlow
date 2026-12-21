#!/bin/bash
set -e

cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
export PYTHONNOUSERSITE=1

if [ ! -d venv ]; then
    for candidate in python3.13 python3.12 python3.11 python3; do
        if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
            "$candidate" -m venv venv
            break
        fi
    done
fi

if [ ! -x venv/bin/python ] || ! venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo 'Python 3.11 or newer is required. Use a supported virtual environment.'
    exit 1
fi

if ! venv/bin/python -c 'import platform, sys; sys.exit(sys.platform == "darwin" and tuple(map(int, platform.mac_ver()[0].split(".")[:2])) < (14, 4))'; then
    echo 'The pinned Qt runtime requires macOS 14.4 or newer.'
    exit 1
fi

venv/bin/python -m pip install -r requirements.txt
