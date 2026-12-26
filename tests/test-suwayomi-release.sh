#!/bin/sh
# Offline contract tests; run with sh tests/test-suwayomi-release.sh.
set -eu

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    exit 1
}

for tool in python3 jq 7z sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || fail "required test command not found: $tool"
done

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
resolver=$root/scripts/suwayomi-release.sh
[ -f "$resolver" ] || fail "resolver not found: $resolver"
work=$(mktemp -d /tmp/test-suwayomi-release.XXXXXX)
trap 'rm -rf -- "${work:?}"' 0
trap 'exit 1' HUP INT TERM
mkdir "$work/bin"
cd "$work"
export TMPDIR="$work"
export PATH="$work/bin:$PATH"
unset GH_TOKEN

repo=Suwayomi/Suwayomi-Server-preview
api=https://api.github.com/repos/$repo/releases
tag=v2.1.0-r1904
name=Suwayomi-Server-$tag.jar
asset_url=https://github.com/$repo/releases/download/$tag/$name

python3 - "$tag" "$name" "$asset_url" <<'PY'
import hashlib
import json
import sys
import zipfile
from pathlib import Path

tag, name, url = sys.argv[1:]
payload = b"dummy class bytes"
version = b"Manifest-Version: 1.0\r\n"


def jar(path, manifest):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        if manifest is not None:
            archive.writestr("META-INF/MANIFEST.MF", manifest + b"\r\n")
        archive.writestr("fixture/Main.class", payload)


jar("good.jar", version + b"Main-Class: fixture.Main\r\n")
jar("no-manifest.jar", None)
jar("no-main.jar", version)
good = Path("good.jar").read_bytes()
Path("truncated.jar").write_bytes(good[:-16])
# Keep the directory, manifest, and length intact but break one entry's CRC.
Path("bad-crc.jar").write_bytes(good.replace(payload, b"D" + payload[1:], 1))
Path("html.jar").write_bytes(b"<html><body>Upstream error</body></html>\n")


def asset(filename="good.jar", **overrides):
    data = Path(filename).read_bytes()
    return {
        "name": name, "state": "uploaded", "browser_download_url": url,
        "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
        **overrides,
    }


def release(case, assets, **overrides):
    response = {"tag_name": tag, "draft": False, "assets": assets, **overrides}
    Path(case + ".json").write_text(json.dumps(response, indent=2), encoding="utf-8")


decoy = asset(name=name + ".sha256", browser_download_url=url + ".sha256")
release("good", [decoy, asset()])
release("no-digest", [asset(digest=None)])
undigested = asset()
del undigested["digest"]
release("missing-digest", [undigested])
release("missing-asset", [decoy])
release("duplicate-asset", [asset(), asset()])
release("not-uploaded", [asset(state="open")])
release("noncanonical-url", [asset(browser_download_url=url.replace("-preview/", "/"))])
release("mismatched-tag", [asset()], tag_name="v2.1.0-r1905")
release("draft", [asset()], draft=True)
release("bad-digest", [asset(digest="sha256:" + "0" * 64)])
release("truncation", [asset(size=len(good) + 1, digest=None)])
for bad in ("html", "bad-crc", "no-manifest", "no-main"):
    release(bad, [asset(bad + ".jar")])
PY

cat > bin/curl <<'MOCK'
#!/bin/sh
set -eu

die() {
    printf '%s\n' "$*" >> "$MOCK_ERRORS"
    exit 2
}

url= output= fail_http=no
while [ "$#" -gt 0 ]; do
    case "$1" in
        --output|--url|--header|-H|--proto|--proto-redir|--retry|--retry-max-time|--connect-timeout|--max-time)
            [ "$#" -ge 2 ] || die "missing value for $1"
            case "$1" in
                --output) output=$2 ;;
                --url) [ -z "$url" ] || die 'multiple URLs'; url=$2 ;;
            esac
            shift ;;
        --fail|-f) fail_http=yes ;;
        --fail-with-body) fail_http=with-body ;;
        -*) ;;
        *) [ -z "$url" ] || die 'multiple URLs'; url=$1 ;;
    esac
    shift
done
case "$output" in
    "$TMPDIR"/*) ;;
    *) die 'expected --output PATH within the test directory' ;;
esac

case "$url" in
    "$MOCK_METADATA_URL") fixture=$MOCK_METADATA; result=$MOCK_METADATA_RESULT ;;
    "$MOCK_ASSET_URL") fixture=$MOCK_ASSET; result=$MOCK_ASSET_RESULT ;;
    *) die "unexpected URL: $url" ;;
esac
printf '%s\n' "$url" >> "$MOCK_CALLS"

# An HTTP error can still deliver a body if curl is not told to fail.
if [ "$result" = http-error ] && [ "$fail_http" = yes ]; then
    exit 22
fi
cat "$fixture" > "$output" || die "could not write fixture: $fixture"
case "$result:$fail_http" in
    http-error:with-body) exit 22 ;;
    partial:*) exit 18 ;;
esac
exit 0
MOCK
chmod +x bin/curl

MOCK_CALLS=$work/calls
MOCK_ERRORS=$work/mock-errors
MOCK_ASSET_URL=$asset_url
export MOCK_CALLS MOCK_ERRORS MOCK_METADATA_URL MOCK_ASSET_URL
export MOCK_METADATA MOCK_METADATA_RESULT MOCK_ASSET MOCK_ASSET_RESULT
dest="$work/output dir/server.jar"
printf '%s\n' "$tag" > expected-tag

# label, expected result, metadata route (or none), metadata fixture, asset fixture,
# expected call count, metadata transfer result, asset transfer result, resolver args.
run_case() {
    label=$1 expected=$2 route=$3 calls=$6
    MOCK_METADATA_URL=$api/$route
    MOCK_METADATA=$work/$4.json MOCK_ASSET=$work/$5.jar
    MOCK_METADATA_RESULT=$7 MOCK_ASSET_RESULT=$8
    shift 8
    : > "$MOCK_CALLS"
    : > "$MOCK_ERRORS"
    : > expected-calls
    if [ "$calls" -ge 1 ]; then printf '%s\n' "$MOCK_METADATA_URL" >> expected-calls; fi
    if [ "$calls" -ge 2 ]; then printf '%s\n' "$MOCK_ASSET_URL" >> expected-calls; fi

    [ ! -e "$dest" ] || rm -f -- "$dest"
    status=0
    sh "$resolver" "$@" > stdout 2> stderr || status=$?
    if [ -s "$MOCK_ERRORS" ] || ! cmp -s expected-calls "$MOCK_CALLS"; then
        cat "$MOCK_ERRORS" >&2
        diff -u expected-calls "$MOCK_CALLS" >&2 || :
        cat stderr >&2
        fail "$label: unexpected curl invocation(s)"
    fi
    if [ "$expected" = failure ]; then
        [ "$status" -ne 0 ] || fail "$label: unexpectedly succeeded"
        [ ! -s stdout ] || fail "$label: printed to stdout on failure"
        [ ! -e "$dest" ] || fail "$label: left a destination after failure"
        return
    fi
    if [ "$status" -ne 0 ]; then
        cat stderr >&2
        fail "$label: resolver exited with status $status"
    fi
    case "$1" in
        resolve) cmp -s expected-tag stdout || fail "$label: stdout was not exactly the tag" ;;
        download) cmp -s "$MOCK_ASSET" "$dest" || fail "$label: wrong or missing destination bytes" ;;
    esac
}

run_case latest-omitted success latest good good 1 ok ok resolve
run_case latest-empty success latest good good 1 ok ok resolve ''
run_case latest-explicit success latest good good 1 ok ok resolve latest
run_case pinned-resolve success "tags/$tag" good good 1 ok ok resolve "$tag"
for invalid in '../bad' 'v1?x' '.leading-dot' '-leading-hyphen' 'has space'; do
    run_case "invalid tag $invalid" failure none good good 0 ok ok resolve "$invalid"
done
run_case invalid-download-tag failure none good good 0 ok ok download 'v1/other' "$dest"

run_case pinned-download success "tags/$tag" good good 2 ok ok download "$tag" "$dest"
run_case null-digest success latest no-digest good 2 ok ok download latest "$dest"
run_case absent-digest success latest missing-digest good 2 ok ok download '' "$dest"

# Give failed HTTP transfers valid bodies so body validation cannot mask ignored status.
run_case metadata-http-error failure latest good good 1 http-error ok resolve
run_case asset-http-error failure latest good good 2 ok http-error download latest "$dest"
run_case partial-transfer failure latest good good 2 ok partial download latest "$dest"
run_case mismatched-tag failure "tags/$tag" mismatched-tag good 1 ok ok download "$tag" "$dest"
for bad in draft missing-asset duplicate-asset not-uploaded noncanonical-url; do
    run_case "$bad" failure latest "$bad" good 1 ok ok download latest "$dest"
done
run_case bad-digest failure latest bad-digest good 2 ok ok download latest "$dest"
# A shorter but valid ZIP isolates the size check from digest and archive validation.
run_case wrong-size failure latest truncation good 2 ok ok download latest "$dest"
run_case truncated failure latest good truncated 2 ok ok download latest "$dest"
for bad in html bad-crc no-manifest no-main; do
    run_case "$bad" failure latest "$bad" "$bad" 2 ok ok download latest "$dest"
done

printf 'PASS: suwayomi-release offline contract tests\n'
