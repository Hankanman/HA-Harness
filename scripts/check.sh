#!/usr/bin/env bash
# Lock, install, check and boot what pyproject.toml now says, then build it.
# The bump and release workflows run this in a job that cannot write.
set -euo pipefail

uv lock
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run basedpyright
uv run pytest -q
# The unit tests never start Home Assistant: boot a bare house, which fails if
# it doesn't come up.
uv run harness new --name boot --with none --days 0 --detach --no-simulate
# Instances boot with --skip-pip, so a package a loaded component needs but
# pyproject.toml lacks only shows in the log (and breaks the UI's service
# list), not in the API coming up.
if grep -n "No module named" instances/boot/home-assistant.log; then
  echo "Home Assistant loaded something that is not installed: pin it in pyproject.toml (see its manifest.json requirements)"
  exit 1
fi
uv run harness destroy --name boot
# `harness export` works a home out without Home Assistant: hold it to what
# homes lived through Home Assistant record.
uv run python scripts/check_export.py
uv build
