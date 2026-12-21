#!/bin/bash
set -e
cd "$(dirname "$0")"
./setup.command
exec venv/bin/python mini_broadcast.py
