#!/bin/bash
set -e
cd "$(dirname "$0")"
./setup.command
exec venv/bin/python main.py
