#!/bin/bash
cd "$(dirname "$0")"
export PYTHONPATH="$(pwd)/lib:$PYTHONPATH"
exec /opt/homebrew/bin/python3.11 server.py