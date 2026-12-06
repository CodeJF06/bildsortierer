#!/bin/bash
# Doppelklick-Starter (macOS). Muss im selben Ordner wie bildsortierer.py liegen.
cd "$(dirname "$0")" || exit 1
exec python3 bildsortierer.py
