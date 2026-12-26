#!/bin/sh
set -eu

if [ "$#" -ne 3 ]; then
    printf 'usage: promote-latest.sh RELEASE IMAGE BUILD_DIGEST\n' >&2
    exit 1
fi

release=$1 image=$2 digest=$3
if ! printf '%s\n' "$digest" | LC_ALL=C grep -Exq 'sha256:[0-9a-f]{64}' || [ "${#digest}" -ne 71 ]; then
    printf 'Suwayomi publication: missing or invalid build digest\n' >&2
    exit 1
fi

# The caller must hold the workflow publication lock. Re-read upstream after
# the versioned image has been pushed; never reuse a build-time eligibility flag.
current=$(sh "$(dirname -- "$0")/suwayomi-release.sh" resolve)
if [ "$release" != "$current" ]; then
    printf 'Suwayomi publication: keeping %s version-only; upstream latest is %s\n' "$release" "$current" >&2
    printf 'false\n'
    exit 0
fi

# Use the immutable index from this build, not the mutable version tag.
docker buildx imagetools create --tag "$image:latest" "$image@$digest" >&2
printf 'true\n'
