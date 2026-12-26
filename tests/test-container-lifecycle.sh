#!/bin/sh
# Run against two locally built linux/amd64 images of the same Suwayomi release.
# Example: sh tests/test-container-lifecycle.sh tachi-checkpoint2:local tachi-checkpoint1:automatic
set -eu

if [ "$#" -ne 2 ]; then
    printf 'Usage: %s CANDIDATE_IMAGE BASELINE_IMAGE\n' "$0" >&2
    exit 2
fi

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
pass() { printf 'PASS: %s\n' "$*"; }

local_image() (
    image=$(docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' -- "$1") ||
        fail "local image not available: $1"
    case "$image" in
        'linux/amd64 '*) printf '%s\n' "${image#* }" ;;
        *) fail "$1 is not a linux/amd64 image ($image)" ;;
    esac
)
candidate=$(local_image "$1")
baseline=$(local_image "$2")
[ "$candidate" != "$baseline" ] || fail 'candidate and checkpoint 1 baseline are the same image'

read -r uuid < /proc/sys/kernel/random/uuid
prefix=tachi-cp2-$uuid
label=io.tachi-docker.lifecycle=$prefix
fresh=$prefix-fresh
existing=$prefix-existing
data=/config/.local/share/Tachidesk
jar=/app/suwayomi-server/Suwayomi-Server.jar
puid=12345
pgid=12346
zone=Asia/Kathmandu
stop_timeout=15
about=/api/v1/settings/about
current=

cleanup() {
    rc=$?
    trap - EXIT HUP INT TERM
    if [ "$rc" -ne 0 ] && [ -n "$current" ]; then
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

start() {
    current=$prefix-$1
    volume=$2 image=$3
    shift 3
    docker run --detach --pull=never --network none --name "$current" --label "$label" \
        --mount "type=volume,source=$volume,target=/config" \
        --env "PUID=$puid" --env "PGID=$pgid" --env UMASK=027 --env "TZ=$zone" \
        "$@" "$image" >/dev/null
}

offline() (
    # Only call with the service stopped. Use the same numeric owner as Java.
    entrypoint=$1
    shift
    docker run --rm --pull=never --network none --label "$label" --no-healthcheck \
        --mount "type=volume,source=$existing,target=/config" \
        --user "$puid:$pgid" --entrypoint "$entrypoint" "$candidate" "$@"
)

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
    offline sh -ec 'sha256sum "$1"; stat -c "%i %y" "$1"' sh "$data/server.conf"
}

assert_config_unchanged() {
    [ "$(snapshot_config)" = "$config_snapshot" ] || fail 'persisted server.conf was rewritten'
}

check_db() (
    # SCRIPT reads the schema and data; IFEXISTS prevents silently creating a new DB.
    # Shell can print SQL errors without exiting nonzero, so also check its output.
    output=$(offline java -cp "$jar" org.h2.tools.Shell \
        -url "jdbc:h2:$data/database;IFEXISTS=TRUE" -user '' -password '' -sql \
        "$1 SCRIPT TO '/tmp/cp2-integrity.sql';
         SELECT CASE WHEN COUNT(*) > 1 THEN 'CP2_SCHEMA_OK' END
           FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = 'PUBLIC';
         SELECT VALUE_TEXT FROM CP2_LIFECYCLE WHERE ID = 1;" 2>&1) || fail "$output"
    if printf '%s\n' "$output" | grep -Eq 'Error:|SQL Exception:' ||
        ! printf '%s\n' "$output" | grep -Fxq CP2_SCHEMA_OK ||
        ! printf '%s\n' "$output" | grep -Fxq checkpoint-1-sentinel; then
        fail "H2 integrity or sentinel check failed: $output"
    fi
)

start fresh "$fresh" "$candidate"
ready 127.0.0.1 4567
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
await 'checkpoint 1 HTTP' has_http 127.0.0.1 4567
baseline_version=$(service_version 127.0.0.1 4567)
[ "$baseline_version" = "$candidate_version" ] ||
    fail "images must contain the same Suwayomi release ($candidate_version != $baseline_version)"
docker stop --timeout "$stop_timeout" "$current" >/dev/null
# Legacy readiness can stall s6 even when HTTP is running. Only the candidate
# must shut down cleanly; still require the stopped baseline DB to be readable.
case "$(state '{{.State.Running}} {{.State.OOMKilled}} {{.State.ExitCode}}')" in
    'false false 0'|'false false 143') ;;
    'false false 137') printf 'NOTE: checkpoint 1 baseline stopped with exit 137\n' ;;
    *) fail 'unexpected baseline stop state' ;;
esac
check_db 'CREATE TABLE CP2_LIFECYCLE (ID INT PRIMARY KEY, VALUE_TEXT VARCHAR NOT NULL);
          INSERT INTO CP2_LIFECYCLE VALUES (1, '\''checkpoint-1-sentinel'\'');'

persisted_ip=127.0.0.2
persisted_port=14567
override_ip=127.0.0.1
override_port=14568
wildcard_port=14569
offline sh -ec '
    grep -Eq "^server\.ip[[:space:]]*=" "$1"
    grep -Eq "^server\.port[[:space:]]*=" "$1"
    sed -i "s/^server\.ip[[:space:]]*=.*/server.ip = \"$2\" # lifecycle fixture/;
            s/^server\.port[[:space:]]*=.*/server.port = $3 # lifecycle fixture/" "$1"
    # Backdate so even an identical rewrite in the same second is visible.
    touch -t 200001010000 "$1"
' sh "$data/server.conf" "$persisted_ip" "$persisted_port"
config_snapshot=$(snapshot_config)

start override "$existing" "$candidate" --env "BIND_IP=$override_ip" --env "BIND_PORT=$override_port"
ready "$override_ip" "$override_port"
expect_refused "$persisted_ip" "$override_port"
expect_refused "$override_ip" "$persisted_port"
normal_stop
assert_config_unchanged
check_db ''
pass 'same-release upgrade preserved H2 data; BIND_IP and BIND_PORT override persisted settings'

start persisted "$existing" "$candidate"
ready "$persisted_ip" "$persisted_port"
expect_refused "$override_ip" "$persisted_port"
expect_refused "$persisted_ip" "$override_port"
normal_stop
docker start "$current" >/dev/null
ready "$persisted_ip" "$persisted_port"
normal_stop
assert_config_unchanged
check_db ''
pass 'persisted IPv4 and port return after removing overrides and survive a stop/start'

start wildcard "$existing" "$candidate" --env BIND_IP=0.0.0.0 --env "BIND_PORT=$wildcard_port"
ready "$override_ip" "$wildcard_port"
has_http "$persisted_ip" "$wildcard_port" || fail 'wildcard did not serve the second loopback IPv4 address'
normal_stop
assert_config_unchanged
pass 'wildcard HTTP responds on both IPv4 addresses and Docker reports healthy'

jdwp_listening() {
    docker logs "$current" 2>&1 | grep -F 'Listening for transport dt_socket at address: 55005' >/dev/null
}

# This JVM is suspended before main(), not at a timing-dependent sleep. JDWP
# listens only on the loopback of this network-isolated disposable container.
start early "$existing" "$candidate" --env \
    'JAVA_TOOL_OPTIONS=-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:55005'
await 'JVM suspended at startup' jdwp_listening
expect_refused "$persisted_ip" "$persisted_port"
health_result=0
docker exec "$current" sh /usr/local/bin/tachidesk-healthcheck || health_result=$?
[ "$health_result" -eq 1 ] || fail "expected unready health check during early startup, got $health_result"
[ "$(state '{{.State.Health.Status}}')" != healthy ] || fail 'Docker reported healthy before Suwayomi started'
stop_cleanly
assert_config_unchanged
check_db ''
pass 'deterministic pre-main stop without Docker SIGKILL; H2 still reads cleanly'
