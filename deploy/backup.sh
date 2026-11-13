#!/usr/bin/env bash
# Daily backup of the account pool (keeps 14 days).
#   ./backup.sh
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/workbuddy2api-hub}
cd "${APP_DIR}"
mkdir -p backups
ts=$(date +%Y%m%d-%H%M%S)
tar czf "backups/accounts-${ts}.tar.gz" accounts
find backups -name 'accounts-*.tar.gz' -mtime +14 -delete
echo "backup ok: backups/accounts-${ts}.tar.gz"
