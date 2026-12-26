#!/bin/sh
set -eu
export LC_ALL=C

fail() {
    printf 'Suwayomi release: %s\n' "$*" >&2
    exit 1
}

get() {
    curl --disable --fail --silent --show-error --location \
        --proto '=https' --proto-redir '=https' --retry 3 --retry-max-time 90 \
        --connect-timeout 15 --max-time 120 "$@"
}

case "${1:-}:$#" in
    resolve-ci:1|resolve-ci:2|download:3) ;;
    *) fail 'usage: suwayomi-release.sh resolve-ci [TAG] | download TAG DESTINATION' ;;
esac

token=${GH_TOKEN:-}
unset GH_TOKEN
case "$token" in
    *"$(printf '\r')"*|*'
'*) fail 'invalid metadata token' ;;
esac

repo=Suwayomi/Suwayomi-Server-preview
request=${2:-latest}
tag_pattern='\A[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\z'
jq -en --arg tag "$request" --arg pattern "$tag_pattern" '$tag | test($pattern)' >/dev/null \
    || fail 'invalid release tag'
endpoint=latest
[ "$request" = latest ] || endpoint=tags/$request

expected=
if [ "$1" = download ]; then
    expected=${SUWAYOMI_SHA256:-}
    if [ -n "$expected" ]; then
        case "$expected" in *[!0-9a-f]*) fail 'invalid expected SHA-256' ;; esac
        [ "${#expected}" -eq 64 ] || fail 'invalid expected SHA-256'
    fi
fi

work=$(mktemp -d)
pending=
trap 'rm -rf -- "$work"; if [ -n "$pending" ]; then rm -f -- "$pending"; fi' EXIT
trap 'exit 1' HUP INT TERM

get_metadata() {
    # Send the optional token only to the API, not to the artifact host.
    set -- --header 'Accept: application/vnd.github+json' --header 'Cache-Control: no-cache' \
        --output "$work/release.json" "https://api.github.com/repos/$repo/releases/$endpoint"
    if [ -n "$token" ]; then
        printf 'Authorization: Bearer %s\n' "$token" | get --header @- "$@"
    else
        get "$@"
    fi
}
get_metadata || fail "could not fetch metadata for '$request'"
unset token

# Normalize one release and one exact JAR. Do not follow an asset URL from metadata.
metadata=$(jq -ers --arg request "$request" --arg expected "$expected" --arg pattern "$tag_pattern" '
    select(length == 1) | .[0]
    | (.tag_name | strings | select(test($pattern))) as $tag
    | select($tag != "latest" and ($request == "latest" or $tag == $request))
    | [.assets | arrays | .[] | select(.name == "Suwayomi-Server-\($tag).jar")]
    | select(length == 1) | .[0]
    | (.digest | if . == null then ""
      else strings | select(test("\\Asha256:[0-9a-f]{64}\\z")) | ltrimstr("sha256:") end) as $digest
    | (if $digest == "" and $expected == ""
       then [.size | numbers | select(. > 0 and . == floor)][0] // "" else "" end) as $size
    | [$tag, $digest, $size] | join("|")
' "$work/release.json") || fail "invalid release or JAR metadata for '$request'"
IFS='|' read -r tag digest size <<EOF
$metadata
EOF
name=Suwayomi-Server-$tag.jar
url=https://github.com/$repo/releases/download/$tag/$name

download() {
    [ -n "$expected" ] || [ -n "$size" ] || fail "missing or invalid size for '$name'"
    get --output "$1" "$url" || fail "could not download '$name'"
    if [ -n "$expected" ]; then
        checksum=$(sha256sum < "$1")
        [ "${checksum%% *}" = "$expected" ] || fail "SHA-256 mismatch for '$name'"
    else
        echo "Suwayomi release: no upstream SHA-256 for $name; checking size and archive" >&2
        [ "$(wc -c < "$1" | tr -d '[:space:]')" = "$size" ] || fail "size mismatch for '$name'"
        7z t -tzip "$1" >/dev/null || fail "invalid JAR archive '$name'"
    fi
}

if [ "$1" = resolve-ci ]; then
    # When building an old tag, bind both runners to the same verified bytes.
    if [ -z "$digest" ] && [ "$request" != latest ]; then
        download "$work/server.jar"
        checksum=$(sha256sum < "$work/server.jar")
        digest=${checksum%% *}
    fi
    [ -n "$digest" ] || fail "latest JAR has no upstream SHA-256"
    printf '%s %s\n' "$tag" "$digest"
    exit 0
fi

expected=${expected:-$digest}
[ -z "$digest" ] || [ "$expected" = "$digest" ] || fail "upstream SHA-256 changed for '$name'"
destination=$3
mkdir -p -- "$(dirname -- "$destination")"
pending=$(mktemp "${destination}.XXXXXX")
download "$pending"
chmod 0644 "$pending"
mv -f -- "$pending" "$destination"
pending=
printf 'Suwayomi release: verified %s\n' "$name" >&2
