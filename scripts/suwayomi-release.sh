#!/bin/sh
set -eu
export LC_ALL=C

fail() {
    printf 'Suwayomi release: %s\n' "$*" >&2
    exit 1
}

valid_tag() {
    case "$1" in ''|[.-]*|*[!A-Za-z0-9_.-]*) return 1 ;; esac
    [ "${#1}" -le 128 ]
}

get() {
    curl --disable --fail --silent --show-error --location \
        --proto '=https' --proto-redir '=https' --retry 3 --retry-max-time 90 \
        --connect-timeout 15 --max-time 120 "$@"
}

case "${1:-}:$#" in
    resolve:1|resolve:2|resolve-ci:1|resolve-ci:2|download:3) ;;
    *) fail 'usage: suwayomi-release.sh {resolve|resolve-ci} [TAG] | download TAG DESTINATION' ;;
esac

repo=Suwayomi/Suwayomi-Server-preview
request=${2:-latest}
valid_tag "$request" || fail 'invalid release tag'
endpoint=latest
[ "$request" = latest ] || endpoint=tags/$request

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
        --output "$work/release.json" "https://api.github.com/repos/$repo/releases/$endpoint" "$@"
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
    [.assets[] | select(.name == $name)] | select(length == 1) | .[0]
    | select(.state == "uploaded" and .browser_download_url == $url)
    | select(.size | type == "number" and . > 0 and . == floor)
' "$work/release.json") || fail "expected one uploaded JAR named '$name' in '$tag'"
digest=$(printf '%s' "$asset" | jq -er '
    .digest | if . == null then "" else strings | select(test("\\Asha256:[0-9a-f]{64}\\z")) | ltrimstr("sha256:") end
') || fail "invalid SHA-256 for '$name'"

if [ "$1" = resolve ]; then
    printf '%s\n' "$tag"
    exit 0
fi

download() {
    get --output "$1" "$url" || fail "could not download '$name'"
    if [ -n "$expected" ]; then
        checksum=$(sha256sum < "$1")
        [ "${checksum%% *}" = "$expected" ] || fail "SHA-256 mismatch for '$name'"
    else
        echo "Suwayomi release: no upstream SHA-256 for $name; checking size and archive" >&2
        size=$(printf '%s' "$asset" | jq -r '.size')
        [ "$(wc -c < "$1" | tr -d '[:space:]')" = "$size" ] || fail "size mismatch for '$name'"
        7z t -tzip "$1" >&2 || fail "invalid JAR archive '$name'"
    fi
}

if [ "$1" = resolve-ci ]; then
    # When building an old tag, bind both runners to the same verified bytes.
    if [ -z "$digest" ] && [ "$request" != latest ]; then
        expected=
        download "$work/server.jar"
        checksum=$(sha256sum < "$work/server.jar")
        digest=${checksum%% *}
    fi
    [ -n "$digest" ] || fail "latest JAR has no upstream SHA-256"
    printf '%s %s\n' "$tag" "$digest"
    exit 0
fi

expected=${SUWAYOMI_SHA256:-$digest}
if [ -n "$expected" ]; then
    case "$expected" in *[!0-9a-f]*) fail 'invalid expected SHA-256' ;; esac
    [ "${#expected}" -eq 64 ] || fail 'invalid expected SHA-256'
    [ -z "$digest" ] || [ "$expected" = "$digest" ] || fail "upstream SHA-256 changed for '$name'"
fi
destination=$3
mkdir -p -- "$(dirname -- "$destination")"
pending=$(mktemp "${destination}.XXXXXX")
download "$pending"
chmod 0644 "$pending"
mv -f -- "$pending" "$destination"
pending=
printf 'Suwayomi release: verified %s\n' "$name" >&2
