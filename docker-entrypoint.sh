#!/bin/sh
# Container entrypoint: fixed host/data-dir defaults plus optional extra flags.
#
# AVITO_EXTRA_ARGS is a space-separated list of additional app.py arguments,
# for example: AVITO_EXTRA_ARGS="--no-scheduler --timeout-seconds 60".
set -eu

exec python app.py \
    --host "${AVITO_HOST:-0.0.0.0}" \
    --data-dir "${AVITO_DATA_DIR:-/data}" \
    ${AVITO_EXTRA_ARGS:-} \
    "$@"
