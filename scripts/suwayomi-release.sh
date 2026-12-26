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

tag_pattern='\A[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\z'
valid_tag() {
    jq -en --arg tag "$1" --arg pattern "$tag_pattern" '$tag | test($pattern)' >/dev/null
}

manifest() {
    skopeo inspect --authfile "$authfile" --raw "docker://$image:$1"
}

missing_manifest() {
    grep -Eqi 'MANIFEST_UNKNOWN:|reading manifest .*: manifest unknown' "$work/registry.err" ||
        { cat "$work/registry.err" >&2; return 1; }
}

release_lookup() {
    printf 'Authorization: Bearer %s\n' "$GH_TOKEN" |
        curl --disable --silent --show-error --retry 2 --max-time 30 --header @- \
            --header 'Accept: application/vnd.github+json' --header 'Cache-Control: no-cache' \
            --output "$work/release.json" --write-out '%{http_code}' \
            "$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/releases/$1"
}

# Called only by the serialized, approval-gated publisher. The versioned OCI
# index is the retry record: once it exists, never rewrite its tag, even if a
# rebuild of the same commit and JAR produces different bytes.
publish() {
    upstream=$1 sha=$2 amd64=$3 arm64=$4
    valid_tag "$upstream" && [ "$upstream" != latest ] || fail 'invalid upstream tag'
    valid_sha "$sha" || fail 'invalid JAR SHA-256'
    [ -s "$amd64" ] && [ -s "$arm64" ] || fail 'missing native image archive from this attempt'
    image=$(printf 'ghcr.io/%s' "$GITHUB_REPOSITORY" | tr '[:upper:]' '[:lower:]')
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    export DOCKER_CONFIG="$work"
    authfile=$work/config.json
    jq -n '{auths:{"ghcr.io":{auth:((env.GITHUB_ACTOR + ":" + env.GH_TOKEN) | @base64)}}}' > "$authfile"
    current=$(sh "$0" resolve-ci)

    repository_exists=true
    if ! skopeo list-tags --authfile "$authfile" "docker://$image" > "$work/tags.json" 2> "$work/registry.err"; then
        # Only an explicit repository-not-found reply permits first publication.
        grep -Eqi 'NAME_UNKNOWN:|fetching tags list: repository name not known to registry' "$work/registry.err" ||
            { cat "$work/registry.err" >&2; return 1; }
        repository_exists=false
        printf '{"Tags":[]}' > "$work/tags.json"
    fi
    tags=$(jq -er '.Tags | if . == null then "" else join("\n") end' "$work/tags.json")
    registry_tags=$(printf '%s\n' "$tags" | packaging_tags "$upstream")
    git_tags=$(git tag --list "$upstream" "$upstream-rc.*")
    last=$(printf '%s\n%s\n' "$registry_tags" "$git_tags" | packaging_tags "$upstream" | sort -V | tail -n 1)

    index='' version=''
    for candidate in $registry_tags; do
        manifest "$candidate" > "$work/candidate.json"
        if jq -e --arg u "$upstream" --arg sha "$sha" --arg rev "$GITHUB_SHA" '
            .annotations | .["io.tachi-docker.upstream"] == $u and .["io.tachi-docker.jar-sha256"] == $sha
            and .["org.opencontainers.image.revision"] == $rev' "$work/candidate.json" >/dev/null; then
            [ -z "$version" ] || fail 'multiple versioned tags match this release'
            version=$candidate
            checksum=$(sha256sum < "$work/candidate.json")
            index=sha256:${checksum%% *}
        fi
    done

    latest_index='' previous='' previous_version='' previous_upstream='' previous_sha=''
    if [ "$repository_exists" = true ] && manifest latest > "$work/latest.json" 2> "$work/registry.err"; then
        checksum=$(sha256sum < "$work/latest.json")
        latest_index=sha256:${checksum%% *}
        previous=$(jq -r '.annotations["org.opencontainers.image.revision"] // ""' "$work/latest.json")
        previous_version=$(jq -r '.annotations["org.opencontainers.image.version"] // ""' "$work/latest.json")
        previous_upstream=$(jq -r '.annotations["io.tachi-docker.upstream"] // ""' "$work/latest.json")
        previous_sha=$(jq -r '.annotations["io.tachi-docker.jar-sha256"] // ""' "$work/latest.json")
        if [ -z "$previous" ]; then
            # Images published before packaging versioning recorded the revision in their config.
            previous=$(skopeo inspect --authfile "$authfile" --override-arch amd64 --config "docker://$image@$latest_index" |
                jq -er '.config.Labels["org.opencontainers.image.revision"]')
        fi
        printf '%s\n' "$previous" | grep -Eq '^[0-9a-f]{40}$' || fail 'invalid revision on latest image'
        git cat-file -e "$previous^{commit}" || fail 'latest image revision is not available in Git'
    elif [ "$repository_exists" = true ]; then
        missing_manifest
    fi

    ahead=true
    if [ -n "$previous" ] && ! git merge-base --is-ancestor "$previous" "$GITHUB_SHA"; then ahead=false; fi
    if [ -z "$version" ]; then
        # Another queued run may already have handled this upstream notification.
        if [ "$GITHUB_EVENT_NAME" = repository_dispatch ] && [ "$previous_upstream $previous_sha" = "$upstream $sha" ]; then
            printf 'Upstream notification already published.\n'
            return
        fi
        if [ "$current" = "$upstream $sha" ] && [ "$ahead" = true ]; then
            version=$upstream
            if [ -n "$last" ]; then
                revision=0
                if [ "$last" != "$upstream" ]; then revision=${last##*.}; fi
                [ "${#revision}" -lt 10 ] || fail 'packaging release counter is too large'
                version=$upstream-rc.$((revision + 1))
            fi
        elif [ "${current%% *}" != "$upstream" ] && [ "$GITHUB_EVENT_NAME" = workflow_dispatch ] && [ -z "$last" ]; then
            version=$upstream # Explicit historical publication, never eligible for latest.
        else
            printf 'No new release for this upstream artifact and packaging revision.\n'
            return
        fi
    fi
    valid_tag "$version" || fail 'derived image tag is invalid'

    status=$(release_lookup "tags/$version")
    case "$status" in
        200)
            if [ -z "$index" ] || [ "$(git rev-parse "refs/tags/$version^{commit}")" != "$GITHUB_SHA" ] ||
                ! jq -e --arg marker "<!-- tachi-docker JAR: $sha -->" \
                    '(.body // "" | split("\n") | map(rtrimstr("\r")) | index($marker)) != null' "$work/release.json" >/dev/null; then
                fail "existing GitHub release does not match $version"
            fi ;;
        404)
            if git show-ref --verify --quiet "refs/tags/$version"; then
                [ -n "$index" ] && [ "$(git rev-parse "refs/tags/$version^{commit}")" = "$GITHUB_SHA" ] ||
                    fail "existing Git tag does not match $version"
            fi ;;
        *) fail "GitHub release lookup failed (HTTP $status)" ;;
    esac

    if [ -z "$index" ]; then
        # Do not rely on tag-list completeness to prevent a version overwrite.
        if [ "$repository_exists" = true ]; then
            if manifest "$version" > /dev/null 2> "$work/registry.err"; then fail "image tag already exists: $version"; fi
            missing_manifest
        fi
        set --
        for file in "$amd64" "$arm64"; do
            archive=oci-archive:$file
            skopeo inspect --raw "$archive" > "$work/platform.json"
            checksum=$(sha256sum < "$work/platform.json")
            reference="$image@sha256:${checksum%% *}"
            skopeo copy --dest-authfile "$authfile" --preserve-digests "$archive" "docker://$reference"
            set -- "$@" "$reference"
        done
        docker buildx imagetools create --tag "$image:$version" \
            --annotation "index:org.opencontainers.image.revision=$GITHUB_SHA" \
            --annotation "index:org.opencontainers.image.version=$version" \
            --annotation "index:io.tachi-docker.upstream=$upstream" \
            --annotation "index:io.tachi-docker.jar-sha256=$sha" \
            --metadata-file "$work/index.json" "$@"
        index=$(jq -er '."containerimage.descriptor".digest' "$work/index.json")
    fi

    if [ "$status" = 404 ]; then
        printf 'Docker image: %s:%s\n\n<!-- tachi-docker upstream: %s -->\n<!-- tachi-docker JAR: %s -->\n' \
            "$image" "$version" "$upstream" "$sha" |
            gh release create "$version" --repo "$GITHUB_REPOSITORY" --target "$GITHUB_SHA" --latest=false --notes-file -
    fi

    # A same-source retry can still be an older packaging tag if the JAR changed.
    if [ "$previous_upstream" = "$upstream" ] && [ "$previous_version" != "$version" ] &&
        [ "$(printf '%s\n%s\n' "$version" "$previous_version" | sort -V | tail -n 1)" = "$previous_version" ]; then
        ahead=false
    fi
    current=$(sh "$0" resolve-ci)
    if [ "$ahead" = true ] && [ "$current" = "$upstream $sha" ]; then
        if [ "$index" != "$latest_index" ]; then
            skopeo copy --authfile "$authfile" --all --preserve-digests "docker://$image@$index" "docker://$image:latest"
        fi
        # If promotion was interrupted after the registry update, reconcile GitHub on retry.
        current=$(sh "$0" resolve-ci)
        if [ "$current" = "$upstream $sha" ]; then
            case $(release_lookup latest) in
                200) published=$(jq -er '.tag_name' "$work/release.json") ;;
                404) published= ;;
                *) fail 'could not verify the latest GitHub release' ;;
            esac
            if [ "$published" != "$version" ]; then gh release edit "$version" --repo "$GITHUB_REPOSITORY" --latest; fi
        fi
    fi
}

packaging_tags() {
    awk -v u="$1" '$0 == u || (index($0, u "-rc.") == 1 && substr($0, length(u)+5) ~ /^[1-9][0-9]*$/)'
}

valid_sha() {
    case "$1" in *[!0-9a-f]*) return 1 ;; esac
    [ "${#1}" -eq 64 ]
}

case "${1:-}:$#" in
    resolve-ci:1|resolve-ci:2|download:3) ;;
    publish:5) publish "$2" "$3" "$4" "$5"; exit ;;
    *) fail 'usage: suwayomi-release.sh resolve-ci [TAG] | download TAG DESTINATION | publish TAG SHA256 AMD64 ARM64' ;;
esac

token=${GH_TOKEN:-}
unset GH_TOKEN
case "$token" in
    *"$(printf '\r')"*|*'
'*) fail 'invalid metadata token' ;;
esac

repo=Suwayomi/Suwayomi-Server-preview
request=${2:-latest}
valid_tag "$request" || fail 'invalid release tag'
endpoint=latest
[ "$request" = latest ] || endpoint=tags/$request

expected=
if [ "$1" = download ]; then
    expected=${SUWAYOMI_SHA256:-}
    [ -z "$expected" ] || valid_sha "$expected" || fail 'invalid expected SHA-256'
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
# Normalize one release and one exact JAR. Do not follow an asset URL from metadata.
read_metadata() {
    get_metadata || fail "could not fetch metadata for '$request'"
    jq -ers --arg request "$request" --arg expected "$expected" --arg pattern "$tag_pattern" '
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
' "$work/release.json" || fail "invalid release or JAR metadata for '$request'"
}

if [ "$request" != latest ] && [ -n "$expected" ]; then
    # CI already resolved this exact upstream JAR; verify its bytes directly.
    tag=$request digest='' size=''
else
    metadata=$(read_metadata)
    IFS='|' read -r tag digest size <<EOF
$metadata
EOF
fi
unset token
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
