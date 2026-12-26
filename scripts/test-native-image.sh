#!/bin/sh
# Run CI's native checks locally with tachi-ci:candidate and (for lifecycle) tachi-ci:baseline.
set -eu

docker_without_proxy() {
    subcommand=$1
    shift
    docker "$subcommand" --env HTTP_PROXY= --env http_proxy= --env HTTPS_PROXY= --env https_proxy= \
        --env FTP_PROXY= --env ftp_proxy= --env ALL_PROXY= --env all_proxy= \
        --env NO_PROXY='*' --env no_proxy='*' "$@"
}

# The test helpers look up these tags locally and never pull. Use digest-pinned
# fixtures, then assign the names expected by the existing local commands.
fixture() {
    docker pull "$1@$2"
    docker tag "$1@$2" "$1"
}

case ${1:-} in
    lifecycle)
        sh tests/test-container-lifecycle.sh tachi-ci:candidate tachi-ci:baseline
        ;;
    integrations)
        uid=$(id -u)
        if [ "$uid" -eq 0 ]; then
            printf 'Run the integration tests as a non-root Docker user.\n' >&2
            exit 2
        fi
        work=$(mktemp -d)
        container=
        trap 'if [ -n "$container" ]; then docker rm -v "$container" >/dev/null || :; fi; rm -rf -- "$work"' EXIT
        container=$(docker_without_proxy create --pull never --network none tachi-ci:candidate)
        docker cp "$container:/app/suwayomi-server/Suwayomi-Server.jar" "$work/server.jar"
        # The suite loads classes from the preview JAR. Keep execution inside
        # a container without runner credentials, network or writable inputs.
        jdk=eclipse-temurin:25.0.5.1_2-jdk-noble@sha256:4b8048a40721206a8880e8cd3a6a699fb3d94be4afb5c8ff587bbd8b303149a1
        python=python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
        docker build --load --tag tachi-ci:config-test - <<EOF
FROM $jdk AS jdk
FROM $python
COPY --from=jdk /opt/java/openjdk /opt/java/openjdk
ENV PATH=/opt/java/openjdk/bin:\$PATH
EOF
        docker_without_proxy run --rm --pull never --network none --read-only --cap-drop ALL \
            --security-opt no-new-privileges --user "$uid:$(id -g)" \
            --tmpfs /tmp:rw,exec,nosuid,nodev --env HOME=/tmp \
            --mount "type=bind,source=$PWD/root/app/suwayomi-server,target=/src/root/app/suwayomi-server,readonly" \
            --mount "type=bind,source=$PWD/tests/test-config-env.py,target=/src/tests/test-config-env.py,readonly" \
            --mount "type=bind,source=$work/server.jar,target=/fixture/server.jar,readonly" \
            tachi-ci:config-test python3 /src/tests/test-config-env.py /fixture/server.jar
        fixture postgres:17.12-alpine sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325
        fixture ghcr.io/flaresolverr/flaresolverr:v3.5.2 sha256:c80ae007ce2ccdcd217a12426e4f039ef763ff90738c808d38810c3e59323767
        fixture ghcr.io/thephaseless/byparr:3.1.1 sha256:c66fa161187b8fa527bfad7eefa2647ea1c553f77df68cbffd6fe83366d1787b
        sh tests/test-database-integration.sh tachi-ci:candidate
        python3 tests/test-solver-integration.py tachi-ci:candidate
        ;;
    *) printf 'usage: %s lifecycle|integrations\n' "$0" >&2; exit 2 ;;
esac
