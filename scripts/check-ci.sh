#!/bin/sh
# Run from the repository root. ShellCheck, actionlint, Docker Compose and 7z are required.
set -eu

shellcheck scripts/*.sh tests/*.sh root/usr/local/bin/tachidesk-* \
    root/etc/s6-overlay/s6-rc.d/*/run root/etc/s6-overlay/s6-rc.d/*/finish
# actionlint 1.7.12 does not recognize the supported queue: max key.
actionlint -ignore 'unexpected key "queue" for "concurrency" section'
node --check tests/test-webview.cjs
sh tests/test-suwayomi-release.sh
sh tests/test-promote-latest.sh
python3 tests/test-upstream-compat.py
python3 tests/test-release-image.py

docker compose --env-file /dev/null -f devCompose.yml config --quiet
docker compose --env-file /dev/null \
    -f examples/compose/compose.yaml -f examples/compose/postgres.yaml \
    -f examples/compose/solver.yaml -f examples/compose/auth-secret.yaml config --quiet
