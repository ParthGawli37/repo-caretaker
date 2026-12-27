#!/usr/bin/env bash
# Installs fixed versions of the scanners. Go and uv check each download against published checksums.
set -euo pipefail
export GOBIN="$HOME/scanners"
mkdir -p "$GOBIN"
[ -x "$GOBIN/gitleaks" ] || go install github.com/zricethezav/gitleaks/v8@v8.30.1 &
[ -x "$GOBIN/osv-scanner" ] || go install github.com/google/osv-scanner/v2/cmd/osv-scanner@v2.8.1 &
uv tool install --quiet semgrep==1.190.0 &
for job in $(jobs -p); do wait "$job"; done
echo "$GOBIN" >> "${GITHUB_PATH:-/dev/null}"
uv tool dir --bin >> "${GITHUB_PATH:-/dev/null}"
