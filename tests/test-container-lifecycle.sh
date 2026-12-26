#!/bin/sh
# Run on native Linux AMD64 or ARM64 against two local images of the same release.
# Build the baseline from the Git ref preceding the changes under test.
# Example: sh tests/test-container-lifecycle.sh tachi-docker:candidate tachi-docker:baseline
set -eu

if [ "$#" -ne 2 ]; then
    printf 'Usage: %s CANDIDATE_IMAGE BASELINE_IMAGE\n' "$0" >&2
    exit 2
fi

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
pass() { printf 'PASS: %s\n' "$*"; }

[ "$(uname -s)" = Linux ] || fail 'native Linux is required'
machine=$(uname -m)
case "$machine" in
    x86_64) platform=linux/amd64 ;;
    aarch64) platform=linux/arm64 ;;
    *) fail "unsupported host architecture: $machine" ;;
esac
daemon=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')
[ "$daemon" = "$platform" ] || fail "Docker daemon is $daemon, expected native $platform"

local_image() (
    image=$(docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' -- "$1") ||
        fail "local image not available: $1"
    case "$image" in
        "$platform "*) printf '%s\n' "${image#* }" ;;
        *) fail "$1 is not a $platform image ($image)" ;;
    esac
)
candidate=$(local_image "$1")
baseline=$(local_image "$2")
[ "$candidate" != "$baseline" ] || fail 'candidate and baseline are the same image'

read -r uuid < /proc/sys/kernel/random/uuid
prefix=tachi-lifecycle-$uuid
label=io.tachi-docker.lifecycle=$prefix
fresh=$prefix-fresh
existing=$prefix-existing
env_config=$prefix-env-config
custom=$prefix-custom
data=/config/.local/share/Tachidesk
jar=/app/suwayomi-server/Suwayomi-Server.jar
puid=12345
pgid=12346
zone=Asia/Kathmandu
stop_timeout=15
about=/api/v1/settings/about
current=
secret_lane=false

cleanup() {
    rc=$?
    trap - EXIT HUP INT TERM
    # Do not dump raw diagnostics from a container that handled credentials.
    if [ "$rc" -ne 0 ] && [ -n "$current" ] && [ "$secret_lane" = false ]; then
        docker container inspect --format '{{json .State}}' "$current" >&2 || :
        docker logs --tail 80 "$current" >&2 || :
    fi
    # Only remove resources carrying this run's unique label.
    containers=$(docker container ls --all --quiet --filter "label=$label") || rc=1
    for id in $containers; do
        docker container rm --force "$id" >/dev/null || rc=1
    done
    volumes=$(docker volume ls --quiet --filter "label=$label") || rc=1
    for name in $volumes; do
        docker volume rm "$name" >/dev/null || rc=1
    done
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

docker volume create --label "$label" "$fresh" >/dev/null
docker volume create --label "$label" "$existing" >/dev/null

docker_run() {
    # Do not inject proxy settings (potentially including credentials) from Docker's client config.
    docker run --env HTTP_PROXY= --env http_proxy= --env HTTPS_PROXY= --env https_proxy= \
        --env FTP_PROXY= --env ftp_proxy= --env ALL_PROXY= --env all_proxy= \
        --env NO_PROXY='*' --env no_proxy='*' "$@"
}

start() {
    current=$prefix-$1
    volume=$2 image=$3
    shift 3
    docker_run --detach --pull=never --network none --name "$current" --label "$label" \
        --mount "type=volume,source=$volume,target=/config" \
        --env "PUID=$puid" --env "PGID=$pgid" --env UMASK=027 --env "TZ=$zone" \
        --env WEB_UI_ENABLED=false --env KCEF_ENABLED=false \
        --env UPDATE_INTERVAL=0 --env 'EXTENSION_STORES=[]' \
        "$@" "$image" >/dev/null
}

offline_volume() (
    # Only call with the service stopped. Use the same numeric owner as Java.
    mounted_volume=$1 entrypoint=$2
    shift 2
    docker_run --rm --pull=never --network none --label "$label" --no-healthcheck \
        --mount "type=volume,source=$mounted_volume,target=/config" \
        --user "$puid:$pgid" --entrypoint "$entrypoint" "${offline_image:-$candidate}" "$@"
)

offline() { offline_volume "$existing" "$@"; }

http() {
    docker exec "$current" curl --disable --noproxy '*' --silent --show-error \
        --max-time 2 "$@"
}

service_version() {
    http --fail "http://$1:$2$about" 2>/dev/null |
        sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
}

state() { docker container inspect --format "$1" "$current"; }

await() (
    description=$1
    shift
    deadline=$(($(date +%s) + 120))
    until "$@"; do
        [ "$(state '{{.State.Running}}')" = true ] || fail "$current exited waiting for $description"
        [ "$(date +%s)" -lt "$deadline" ] || fail "timed out waiting for $description ($current)"
        sleep 1
    done
)

has_http() { [ -n "$(service_version "$1" "$2")" ]; }
has_health() { [ "$(state '{{if .State.Health}}{{.State.Health.Status}}{{end}}')" = healthy ]; }

ready() {
    await "Suwayomi HTTP at $1:$2" has_http "$1" "$2"
    await 'Docker healthy' has_health
    docker exec "$current" sh /usr/local/bin/tachidesk-healthcheck || fail 'direct health check failed'
}

expect_refused() {
    result=0
    http --output /dev/null "http://$1:$2$about" 2>/dev/null || result=$?
    [ "$result" -eq 7 ] || fail "expected connection refused at $1:$2, got curl exit $result"
}

normal_stop() {
    since=$(state '{{.State.StartedAt}}')
    stop_cleanly
    docker logs --since "$since" "$current" 2>&1 | grep -F 'Javalin has stopped' >/dev/null ||
        fail 'Suwayomi did not report a graceful HTTP shutdown'
}

stop_cleanly() {
    docker stop --timeout "$stop_timeout" "$current" >/dev/null
    stopped=$(state '{{.State.Running}} {{.State.OOMKilled}} {{.State.ExitCode}}')
    case "$stopped" in
        'false false 0'|'false false 143') ;;
        *) fail "unexpected stop state: $stopped (running, OOM-killed, exit code)" ;;
    esac
}

snapshot_config() {
    offline_volume "${1:-$existing}" sh -ec 'sha256sum "$1"; stat -c "%i %y" "$1"' sh "$data/server.conf"
}

assert_config_unchanged() {
    [ "$(snapshot_config "${1:-$existing}")" = "$config_snapshot" ] || fail 'persisted server.conf was rewritten'
}

assert_data_root() {
    [ "$(docker exec "$current" cat /run/tachidesk/data-root)" = "$1" ] || fail 'unexpected runtime data root'
}

logged() { docker logs "$current" 2>&1 | grep -Fq "$1"; }

await_config_rejection() {
    await 'configuration rejection' logged 'Configuration preparation failed; Suwayomi was not started.'
    logged "$1" || fail "expected initialization diagnostic: $1"
    docker exec "$current" sh -ec '[ ! -e "$1" ] && [ ! -L "$1" ]' sh /run/tachidesk/data-root ||
        fail 'failed initialization left a runtime data-root marker or could not be inspected'
}

check_db() (
    # SCRIPT reads the schema and data; IFEXISTS prevents silently creating a new DB.
    # Shell can print SQL errors without exiting nonzero, so also check its output.
    output=$(offline java -cp "$jar" org.h2.tools.Shell \
        -url "jdbc:h2:$data/database;IFEXISTS=TRUE" -user '' -password '' -sql \
        "$1 SCRIPT TO '/tmp/lifecycle-integrity.sql';
         SELECT CASE WHEN COUNT(*) > 1 THEN 'LIFECYCLE_SCHEMA_OK' END
           FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = 'PUBLIC';
         SELECT VALUE_TEXT FROM LIFECYCLE_PROBE WHERE ID = 1;" 2>&1) || fail "$output"
    if printf '%s\n' "$output" | grep -Eq 'Error:|SQL Exception:' ||
        ! printf '%s\n' "$output" | grep -Fxq LIFECYCLE_SCHEMA_OK ||
        ! printf '%s\n' "$output" | grep -Fxq lifecycle-sentinel; then
        fail "H2 integrity or sentinel check failed: $output"
    fi
)

start fresh "$fresh" "$candidate"
ready 127.0.0.1 4567
assert_data_root "$data"
candidate_version=$(service_version 127.0.0.1 4567)
docker exec "$current" sh -ec '
    pid=$(s6-svstat -o pid /run/service/svc-tachidesk)
    [ "$(cat "/proc/$pid/comm")" = java ]
    [ "$(id -u abc):$(id -g abc)" = "$2:$3" ]
    awk -v uid="$2" -v gid="$3" '\''
        $1 == "Uid:" { u = ($2 == uid && $3 == uid && $4 == uid && $5 == uid) }
        $1 == "Gid:" { g = ($2 == gid && $3 == gid && $4 == gid && $5 == gid) }
        $1 == "Umask:" { m = ($2 ~ /^0*27$/) }
        END { exit !(u && g && m) }
    '\'' "/proc/$pid/status"
    s6-setuidgid abc sh -c '\''tr "\000" "\n" < "/proc/$1/environ"'\'' sh "$pid" |
        grep -Fx "TZ=$4" >/dev/null
    [ "$(date +%z)" = +0545 ]
    for path in "$1" "$1/server.conf" "$1/database.mv.db"; do
        [ "$(stat -c "%u:%g" "$path")" = "$2:$3" ]
    done
' sh "$data" "$puid" "$pgid" "$zone" || fail 'JVM identity, data ownership, UMASK or TZ mismatch'
normal_stop
pass 'fresh default HTTP and Docker health, custom PUID/PGID, UMASK, TZ and graceful stop'

start baseline "$existing" "$baseline"
await 'baseline HTTP' has_http 127.0.0.1 4567
baseline_version=$(service_version 127.0.0.1 4567)
[ -n "$candidate_version" ] && [ -n "$baseline_version" ] || fail 'could not identify both Suwayomi releases'
[ "$baseline_version" = "$candidate_version" ] ||
    fail "images must contain the same Suwayomi release ($candidate_version != $baseline_version)"
docker stop --timeout "$stop_timeout" "$current" >/dev/null
# Legacy readiness can stall s6 even when HTTP is running. Only the candidate
# must shut down cleanly; still require the stopped baseline DB to be readable.
case "$(state '{{.State.Running}} {{.State.OOMKilled}} {{.State.ExitCode}}')" in
    'false false 0'|'false false 143') ;;
    'false false 137') printf 'NOTE: baseline stopped with exit 137\n' ;;
    *) fail 'unexpected baseline stop state' ;;
esac
offline_image=$baseline check_db 'CREATE TABLE LIFECYCLE_PROBE (ID INT PRIMARY KEY, VALUE_TEXT VARCHAR NOT NULL);
          INSERT INTO LIFECYCLE_PROBE VALUES (1, '\''lifecycle-sentinel'\'');'

original_ip=127.0.0.2
original_port=14567
override_ip=127.0.0.1
override_port=14568
wildcard_port=14569
# Seed non-default saved values in the baseline's generated config.
offline sh -ec '
    grep -Eq "^server\.ip[[:space:]]*=" "$1"
    grep -Eq "^server\.port[[:space:]]*=" "$1"
    sed -i "s/^server\.ip[[:space:]]*=.*/server.ip = \"$2\"/;
            s/^server\.port[[:space:]]*=.*/server.port = $3/" "$1"
' sh "$data/server.conf" "$original_ip" "$original_port"

start override "$existing" "$candidate" --env "BIND_IP=$override_ip" --env "BIND_PORT=$override_port"
ready "$override_ip" "$override_port"
expect_refused "$original_ip" "$override_port"
expect_refused "$override_ip" "$original_port"
normal_stop
check_db ''
pass 'same-release upgrade preserved H2 data and used the requested IPv4 address and port'

# Snapshot after a full startup so upstream config migration, if needed, is
# complete before comparing the file across starts with no overrides.
config_snapshot=$(snapshot_config)
start saved "$existing" "$candidate"
ready "$override_ip" "$override_port"
expect_refused "$original_ip" "$override_port"
expect_refused "$override_ip" "$original_port"
normal_stop
assert_config_unchanged
docker start "$current" >/dev/null
ready "$override_ip" "$override_port"
normal_stop
assert_config_unchanged
check_db ''
pass 'BIND_IP and BIND_PORT persist without the variables and survive a restart without rewriting server.conf'

start wildcard "$existing" "$candidate" --env BIND_IP=0.0.0.0 --env "BIND_PORT=$wildcard_port"
ready "$override_ip" "$wildcard_port"
has_http "$original_ip" "$wildcard_port" || fail 'wildcard did not serve the second loopback IPv4 address'
expect_refused "$override_ip" "$override_port"
normal_stop
config_snapshot=$(snapshot_config)

start saved-wildcard "$existing" "$candidate"
ready "$override_ip" "$wildcard_port"
has_http "$original_ip" "$wildcard_port" || fail 'saved wildcard did not serve the second loopback IPv4 address'
expect_refused "$override_ip" "$override_port"
normal_stop
assert_config_unchanged
pass 'saved wildcard serves both IPv4 addresses on the new port and Docker reports healthy'

jdwp_listening() {
    docker logs "$current" 2>&1 | grep -F 'Listening for transport dt_socket at address: 55005' >/dev/null
}

# This JVM is suspended before main(), not at a timing-dependent sleep. JDWP
# listens only on the loopback of this network-isolated disposable container.
start early "$existing" "$candidate" --env \
    'JAVA_TOOL_OPTIONS=-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:55005'
await 'JVM suspended at startup' jdwp_listening
expect_refused "$override_ip" "$wildcard_port"
health_result=0
docker exec "$current" sh /usr/local/bin/tachidesk-healthcheck || health_result=$?
[ "$health_result" -eq 1 ] || fail "expected unready health check during early startup, got $health_result"
[ "$(state '{{.State.Health.Status}}')" != healthy ] || fail 'Docker reported healthy before Suwayomi started'
stop_cleanly
assert_config_unchanged
check_db ''
pass 'deterministic pre-main stop without Docker SIGKILL; H2 still reads cleanly'

# A writable single-file bind mount cannot be replaced by rename, even for
# root. Bind the existing volume's file back onto itself so both starts use
# exactly the same on-disk config on the daemon host.
retry_port=14570
config_mount=$(docker volume inspect --format '{{.Mountpoint}}' "$existing")
start blocked-write "$existing" "$candidate" --env "BIND_PORT=$retry_port" \
    --mount "type=bind,source=$config_mount/${data#/config/}/server.conf,target=$data/server.conf"
await_config_rejection 'Cannot atomically replace server.conf'
stop_cleanly
docker container rm "$current" >/dev/null
assert_config_unchanged
offline sh -ec '[ -z "$(find "$1" -maxdepth 1 -name ".server.conf-*.conf" -print)" ]' sh "$data" ||
    fail 'failed atomic write left a staged configuration behind'
start retry-write "$existing" "$candidate" --env "BIND_PORT=$retry_port"
ready "$override_ip" "$retry_port"
expect_refused "$override_ip" "$wildcard_port"
normal_stop
check_db ''
pass 'blocked atomic replacement preserved server.conf, cleaned its staging file and recovered on retry'

xdg=/config/custom-data
docker volume create --label "$label" "$custom" >/dev/null
start custom-root "$custom" "$candidate" --env "XDG_DATA_HOME=$xdg"
ready "$override_ip" 4567
assert_data_root "$xdg/Tachidesk"
normal_stop
start saved-root "$custom" "$candidate"
ready "$override_ip" 4567
assert_data_root "$xdg/Tachidesk"
docker exec "$current" sh -ec '[ -f "$1/database.mv.db" ] && [ ! -e "$2" ]' sh "$xdg/Tachidesk" "$data" ||
    fail 'restart did not use the persisted custom data directory exclusively'
normal_stop
pass 'custom XDG data root is reused after removing XDG_DATA_HOME'

# Keep synthetic credential files and authenticated requests off the command
# line. The fixture volume is independent of the fresh and upgrade tests.
secret_lane=true
secret_dir=/config/.lifecycle-secrets
auth_user=lifecycle-fixture
auth_url=http://127.0.0.1:4567$about
docker volume create --label "$label" "$env_config" >/dev/null
# Expand the arguments and password in the container shell, not on the host.
# shellcheck disable=SC2016
docker_run --rm --interactive --pull=never --network none --label "$label" --no-healthcheck \
    --mount "type=volume,source=$env_config,target=/config" \
    --user 0:0 --entrypoint sh "$candidate" -ec '
        umask 077
        mkdir "$1"
        for source in upstream linuxserver; do
            IFS= read -r password
            printf "%s\n" "$password" > "$1/$source"
        done
        printf "left\nright\n\n\n" > "$1/multiline"
        printf "CRLF\r\n" > "$1/crlf"
        : > "$1/empty"
        chown "$2" "$1" "$1"/*
    ' sh "$secret_dir" "$puid:$pgid" <<'SYNTHETIC_PASSWORDS'
fixture "quoted" 'apostrophe' \ / & $ #
linuxserver & $ / \ "fallback"
SYNTHETIC_PASSWORDS

has_fixture_auth() {
    code=$(docker exec "$current" sh -ec '
        password=$(cat "$1")
        printf "Authorization: Basic %s\n" "$(printf "%s:%s" "$2" "$password" | base64 | tr -d "\n")" |
            curl --disable --noproxy "*" --silent --max-time 2 --header @- \
                --output /dev/null --write-out "%{http_code}" "$3"
    ' sh "$secret_dir/$1" "$auth_user" "$auth_url" 2>/dev/null) && [ "$code" = 200 ]
}

auth_ready() {
    await 'authenticated HTTP' has_fixture_auth "$1"
    response=$(http --dump-header - --output /dev/null "$auth_url" 2>/dev/null) ||
        fail 'unauthenticated request did not receive an HTTP response'
    if ! printf '%s\n' "$response" | grep -Eq '^HTTP/[^ ]+ (401|404)([[:space:]]|$)' ||
        ! printf '%s\n' "$response" | grep -iq '^WWW-Authenticate: Basic'; then
        fail 'unauthenticated request was not rejected'
    fi
    await 'Docker healthy with authentication enabled' has_health
}

start auth-file "$env_config" "$candidate" --env AUTH_MODE=BASIC_AUTH --env "AUTH_USERNAME=$auth_user" \
    --env "AUTH_PASSWORD_FILE=$secret_dir/upstream"
auth_ready upstream
[ "$(docker exec "$current" stat -c '%a %u:%g' "$data/server.conf")" = "600 $puid:$pgid" ] ||
    fail 'server.conf containing credentials must be private and owned by the service user'
normal_stop
pass 'AUTH_PASSWORD_FILE supplies the exact password; server.conf is private'

# Command substitution would discard the very newlines this tests. Remove a
# sentinel after substitution instead, without putting real credentials in env.
file_env_direct=$(printf 'direct\n\n.')
file_env_direct=${file_env_direct%.}
start auth-linuxserver "$env_config" "$candidate" --env "FILE__AUTH_PASSWORD=$secret_dir/linuxserver" \
    --env "FILE__TACHI_TEST_MULTILINE=$secret_dir/multiline" \
    --env "FILE__TACHI_TEST_CRLF=$secret_dir/crlf" \
    --env "FILE__TACHI_TEST_EMPTY=$secret_dir/empty" --env TACHI_TEST_EMPTY=overridden \
    --env "FILE__TACHI_TEST_MISSING=$secret_dir/missing" --env "TACHI_TEST_MISSING=$file_env_direct" \
    --env "FILE__TACHI_TEST_ABSENT=$secret_dir/missing" \
    --env "TACHI_TEST_DIRECT=$file_env_direct"
auth_ready linuxserver
docker exec "$current" /usr/bin/with-contenv sh -ec '
    expected=$(printf "left\nright\n\n.")
    [ "$TACHI_TEST_MULTILINE" = "${expected%.}" ]
    [ "$TACHI_TEST_CRLF" = "$(printf "CRLF\r")" ]
    [ -z "${TACHI_TEST_EMPTY+x}" ]
    [ -z "${TACHI_TEST_ABSENT+x}" ]
    expected=$(printf "direct\n\n.")
    [ "$TACHI_TEST_DIRECT" = "${expected%.}" ]
    [ "$TACHI_TEST_MISSING" = "${expected%.}" ]
' || fail 'LinuxServer FILE__ and direct values were not preserved in the service environment'
normal_stop
config_snapshot=$(snapshot_config "$env_config")

start auth-saved "$env_config" "$candidate"
auth_ready linuxserver
normal_stop
assert_config_unchanged "$env_config"
pass 'LinuxServer FILE__AUTH_PASSWORD persists; service env preserves embedded newlines, CRLF, direct and missing values'

reject_config() {
    lane=$1 diagnostic=$2
    shift 2
    start "$lane" "$env_config" "$candidate" "$@"
    await_config_rejection "$diagnostic"
    stop_cleanly
    assert_config_unchanged "$env_config"
}

reject_config missing-secret 'Cannot read AUTH_PASSWORD_FILE' \
    --env "AUTH_PASSWORD_FILE=$secret_dir/missing" --env BIND_PORT=14570
reject_config invalid-bind 'Invalid BIND_PORT' --env BIND_IP=127.0.0.2 --env BIND_PORT=65536
pass 'invalid secret path and bind each leave server.conf unchanged and publish no runtime data-root marker'
