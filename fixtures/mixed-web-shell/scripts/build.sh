#!/usr/bin/env bash
set -euo pipefail

source "./lib.sh"
export BUILD_MODE="production"

build_frontend() {
  npm run build > "../build.log"
  psql -c 'SELECT refund_id FROM business.refund'
  psql --command "SELECT $REPORT_COLUMNS FROM business.refund"
  log_message "$BUILD_MODE"
}

build_frontend
