#!/bin/sh
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/bin"
export PATH="$work/bin:$PATH"
unset GH_TOKEN

export UPSTREAM="$work/upstream" REGISTRY_STATE="$work/registry" CALLS="$work/calls"
old=v2.4.2366
new=v2.4.2539
newest=v2.4.2540
image=ghcr.io/example/tachi-docker
old_digest=sha256:1111111111111111111111111111111111111111111111111111111111111111
new_digest=sha256:2222222222222222222222222222222222222222222222222222222222222222
newest_digest=sha256:3333333333333333333333333333333333333333333333333333333333333333

cat > "$work/bin/curl" <<'MOCK'
#!/bin/sh
set -eu
while [ "$#" -gt 0 ]; do
    case "$1" in
        --output) output=$2; shift ;;
        https://*) url=$1 ;;
    esac
    shift
done
repo=Suwayomi/Suwayomi-Server-preview
[ "$url" = "https://api.github.com/repos/$repo/releases/latest" ]
printf 'lookup\n' >> "$CALLS"
tag=$(cat "$UPSTREAM")
[ "$tag" != unavailable ] || exit 22
name=Suwayomi-Server-$tag.jar
jq -n --arg tag "$tag" --arg name "$name" --arg url "https://github.com/$repo/releases/download/$tag/$name" \
    '{tag_name:$tag,draft:false,assets:[{name:$name,state:"uploaded",browser_download_url:$url,size:1}]}' > "$output"
MOCK

cat > "$work/bin/docker" <<'MOCK'
#!/bin/sh
set -eu
[ "$#" -eq 6 ] && [ "$1 $2 $3 $4" = 'buildx imagetools create --tag' ]
[ "$5" = ghcr.io/example/tachi-docker:latest ]
case "$6" in ghcr.io/example/tachi-docker@sha256:*) ;; *) exit 1 ;; esac
printf 'promote %s\n' "$6" >> "$CALLS"
[ "${DOCKER_FAIL:-no}" = no ] || exit 1
printf '%s\n' "$6" > "$REGISTRY_STATE"
MOCK
chmod +x "$work/bin/curl" "$work/bin/docker"

run_case() {
    label=$1 current=$2 release=$3 digest=$4 expected=$5 registry=$6
    printf '%s\n' "$current" > "$UPSTREAM"
    : > "$CALLS"
    status=0
    result=$(sh "$root/scripts/promote-latest.sh" "$release" "$image" "$digest" 2> "$work/error") || status=$?
    case "$expected" in
        true|false) [ "$status" -eq 0 ] && [ "$result" = "$expected" ] || { cat "$work/error" >&2; exit 1; } ;;
        fail) [ "$status" -ne 0 ] && [ -z "$result" ] ;;
    esac
    case "$expected:${DOCKER_FAIL:-no}" in
        true:*|fail:yes) printf 'lookup\npromote %s@%s\n' "$image" "$digest" > "$work/expected" ;;
        *) printf 'lookup\n' > "$work/expected" ;;
    esac
    [ "$digest" != invalid ] || : > "$work/expected"
    diff -u "$work/expected" "$CALLS"
    [ "$(cat "$REGISTRY_STATE")" = "$image@$registry" ]
    printf 'PASS: %s\n' "$label"
}

printf '%s@%s\n' "$image" "$old_digest" > "$REGISTRY_STATE"
run_case 'new release arrives during old build' "$new" "$old" "$old_digest" false "$old_digest"
run_case 'current release promotes by immutable index digest' "$new" "$new" "$new_digest" true "$new_digest"
run_case 'older build reaches promotion after newer build' "$new" "$old" "$old_digest" false "$new_digest"
run_case 'manual rerun retains original historical selection' "$new" "$old" "$old_digest" false "$new_digest"
run_case 'explicit historical release remains version-only' "$new" "$old" "$old_digest" false "$new_digest"
run_case 'newest of close releases runs before intermediate release' "$newest" "$newest" "$newest_digest" true "$newest_digest"
run_case 'intermediate release runs last' "$newest" "$new" "$new_digest" false "$newest_digest"
printf '%s@%s\n' "$image" "$old_digest" > "$REGISTRY_STATE"
DOCKER_FAIL=yes run_case 'older release fails to promote while still current' "$new" "$new" "$new_digest" fail "$old_digest"
run_case 'newer release succeeds before failed run retries' "$newest" "$newest" "$newest_digest" true "$newest_digest"
run_case 'older publication retry rechecks upstream' "$newest" "$new" "$new_digest" false "$newest_digest"
run_case 'upstream outage fails closed' unavailable "$newest" "$newest_digest" fail "$newest_digest"
run_case 'invalid build digest fails closed' "$newest" "$newest" invalid fail "$newest_digest"
