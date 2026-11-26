#!/usr/bin/env bash
# Regenerate requirements.lock and requirements-dev.lock (exact versions + hashes) with the Python that CI and the
# Docker image use (3.12, Linux), whatever your own machine has. Run after changing dependencies in pyproject.toml.
set -euo pipefail
cd "$(dirname "$0")/.."
docker run --rm -v "$PWD":/src -w /src python:3.12-slim bash -c '
  pip install -q pip-tools
  pip-compile -q --generate-hashes --strip-extras --allow-unsafe -o requirements.lock pyproject.toml
  pip-compile -q --generate-hashes --strip-extras --allow-unsafe --extra dev -o requirements-dev.lock pyproject.toml
'
echo "wrote requirements.lock and requirements-dev.lock: review the diff and commit"
