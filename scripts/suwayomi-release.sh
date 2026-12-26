#!/bin/sh
set -eu

fail() {
    printf 'Suwayomi release: %s\n' "$*" >&2
    exit 1
}

valid_tag() {
    # Keep the exact upstream tag safe as a URL path segment and an OCI image tag.
    case "$1" in
        ''|[.-]*|*[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-]*) return 1 ;;
    esac
    [ "${#1}" -le 128 ]
}

get() {
    curl --disable --fail --silent --show-error --location \
        --proto '=https' --proto-redir '=https' --retry 3 --retry-max-time 90 \
        --connect-timeout 15 --max-time 120 "$@"
}

case "${1:-}:$#" in
    resolve:1|resolve:2|download:3) ;;
    *) fail 'usage: suwayomi-release.sh resolve [TAG] | download TAG DESTINATION' ;;
esac

repo=Suwayomi/Suwayomi-Server-preview
request=${2:-latest}
endpoint=https://api.github.com/repos/$repo/releases
if [ "$request" = latest ]; then
    endpoint=$endpoint/latest
else
    valid_tag "$request" || fail 'invalid release tag'
    endpoint=$endpoint/tags/$request
fi

work=$(mktemp -d)
pending=
trap 'rm -rf -- "$work"; if [ -n "$pending" ]; then rm -f -- "$pending"; fi' EXIT
trap 'exit 1' HUP INT TERM

get_metadata() {
    # Send the optional token only to the API, not to the artifact host.
    if [ -n "${GH_TOKEN:-}" ]; then
        set -- --header "Authorization: Bearer $GH_TOKEN"
    fi
    get --header 'Accept: application/vnd.github+json' --header 'Cache-Control: no-cache' \
        --output "$work/release.json" "$endpoint" "$@"
}
get_metadata \
    || fail "could not fetch metadata for '$request'"

tag=$(jq -er '. | select(.draft == false) | .tag_name | strings' "$work/release.json") \
    || fail "missing published release tag for '$request'"
valid_tag "$tag" && [ "$tag" != latest ] || fail 'invalid tag in release metadata'
[ "$request" = latest ] || [ "$request" = "$tag" ] || fail "metadata does not match '$request'"

name=Suwayomi-Server-$tag.jar
url=https://github.com/$repo/releases/download/$tag/$name
asset=$(jq -ce --arg name "$name" --arg url "$url" '
    [.assets[] | select(.name == $name)]
    | select(length == 1) | .[0]
    | select(.state == "uploaded" and .browser_download_url == $url)
    | select(.size | type == "number" and . > 0 and . == floor)
' "$work/release.json") || fail "expected one uploaded JAR named '$name' in '$tag'"

if [ "$1" = resolve ]; then
    printf '%s\n' "$tag"
    exit 0
fi

destination=$3
mkdir -p -- "$(dirname -- "$destination")"
pending=$(mktemp "${destination}.XXXXXX")
get --output "$pending" "$url" || fail "could not download '$name'"
size=$(jq -er '.size' <<EOF
$asset
EOF
)
[ "$(wc -c < "$pending" | tr -d '[:space:]')" = "$size" ] || fail "size mismatch for '$name'"

digest=$(jq -er '.digest | if . == null then "" else strings | select(length == 71 and test("^sha256:[a-f0-9]{64}$")) end' <<EOF
$asset
EOF
) || fail "invalid or unsupported digest for '$name'"
if [ -n "$digest" ]; then
    checksum=$(sha256sum < "$pending")
    [ "${checksum%% *}" = "${digest#sha256:}" ] || fail "SHA-256 mismatch for '$name'"
else
    printf 'Suwayomi release: no GitHub asset digest for %s; checking size and JAR structure only\n' "$name" >&2
fi

if ! archive_log=$(7z t -tzip "$pending" 2>&1); then
    printf '%s\n' "$archive_log" >&2
    fail "invalid JAR archive '$name'"
fi
manifest=$(7z e -so -tzip "$pending" META-INF/MANIFEST.MF) || fail "could not read manifest in '$name'"
[ -n "$manifest" ] || fail "missing manifest in '$name'"
printf '%s\n' "$manifest" | grep -q '^Main-Class: [[:alnum:]_$.]' || fail "no Main-Class in '$name'"
chmod 0644 "$pending"
mv -f -- "$pending" "$destination"
pending=
printf 'Suwayomi release: verified %s\n' "$name" >&2
