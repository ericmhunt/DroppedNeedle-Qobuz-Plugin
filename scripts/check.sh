#!/usr/bin/env bash
set -euo pipefail

python -m ruff check .
python -m isort --check-only --profile black .
python -m unittest discover -s tests -v
python -m compileall -q plugin.py qobuz_api.py tests
python -c 'import tomllib; from pathlib import Path; config = tomllib.loads(Path("plugin.toml").read_text()); assert config.get("plugin", {}).get("version"), "plugin.version is missing"'
