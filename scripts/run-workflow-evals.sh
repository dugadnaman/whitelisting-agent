#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
exec python -m pytest -vv --tb=short \
  tests/test_dashboard_browser.py \
  tests/test_workflow_evals.py \
  "$@"
