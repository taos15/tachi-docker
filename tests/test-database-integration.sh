#!/bin/sh
# Integration test for PostgreSQL support in the Suwayomi container.
# Covers file and direct credentials, Hikari on and off, a custom schema,
# persistence across restart, outage recovery, initial unavailability and
# graceful shutdown. Uses a disposable PostgreSQL container and labelled
# resources only; never reads or writes production data.
# Usage: sh tests/test-database-integration.sh IMAGE
# Requires Linux, Docker, jq and a non-root user. Pull postgres:17.12-alpine first.
set -eu

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
pass() { printf 'PASS: %s\n' "$*"; }

[ "$#" -eq 1 ] || { printf 'Usage: %s IMAGE\n' "$0" >&2; exit 2; }
image=$(docker image inspect --format '{{.Id}}' -- "$1")
pg_image=$(docker image inspect --format '{{.Id}}' postgres:17.12-alpine)
puid=$(id -u)
pgid=$(id -g)
[ "$puid" -ne 0 ] || fail 'run as a non-root user'
command -v jq >/dev/null || fail 'jq is required'

read -r uuid < /proc/sys/kernel/random/uuid
run=tachi-db-$uuid
label=io.tachi-docker.database-test=$run
net=$run-net
pg=$run-pg
work=$(mktemp -d "${TMPDIR:-/tmp}/tachi-db-test.XXXXXX")
Q_CAT='{"query":"{ categories { nodes { id name } } }"}'

cleanup() {
    rc=$?
    trap - EXIT HUP INT TERM
    ids=$(docker container ls -aq --filter "label=$label" 2>/dev/null) || ids=
    if [ "$rc" -ne 0 ]; then
        # Both the database and application handled the synthetic password.
        for id in $ids; do
            docker container inspect --format '{{.Name}}: {{.State.Status}} (exit {{.State.ExitCode}}, OOM={{.State.OOMKilled}})' "$id" >&2 || :
        done
    fi
    for id in $ids; do docker container rm -f "$id" >/dev/null 2>&1 || rc=1; done
    vols=$(docker volume ls -q --filter "label=$label" 2>/dev/null) || vols=
    for v in $vols; do docker volume rm "$v" >/dev/null 2>&1 || rc=1; done
    nets=$(docker network ls -q --filter "label=$label" 2>/dev/null) || nets=
    for n in $nets; do docker network rm "$n" >/dev/null 2>&1 || rc=1; done
    rm -rf -- "$work"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# Synthetic password with characters that must survive untouched.
umask 077
hex=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
pw=$(printf 'cp4&$/\\"\047%%-%s' "$hex")
printf '%s' "$pw" > "$work/db-password"

docker_run() {
    # The fixtures do not need Docker's configured client proxies or their credentials.
    docker run --env HTTP_PROXY= --env http_proxy= --env HTTPS_PROXY= --env https_proxy= \
        --env FTP_PROXY= --env ftp_proxy= --env ALL_PROXY= --env all_proxy= \
        --env NO_PROXY='*' --env no_proxy='*' "$@"
}

docker network create --internal --label "$label" "$net" >/dev/null
for volume in pgdata pooled direct; do
    docker volume create --label "$label" "$run-$volume" >/dev/null
done
docker_run --detach --pull=never --name "$pg" --label "$label" --network "$net" \
    --network-alias postgres \
    --mount "type=volume,source=$run-pgdata,target=/var/lib/postgresql/data" \
    --mount "type=bind,source=$work/db-password,target=/run/secrets/db-password,readonly" \
    -e POSTGRES_USER=tachi -e POSTGRES_DB=tachi \
    -e POSTGRES_PASSWORD_FILE=/run/secrets/db-password \
    "$pg_image" >/dev/null

await_pg() {
    i=0
    until docker exec "$pg" pg_isready -h 127.0.0.1 -U tachi -d tachi >/dev/null 2>&1; do
        i=$((i + 1)); [ "$i" -le 90 ] || fail 'PostgreSQL did not accept connections'
        sleep 1
    done
}
sql() { docker exec "$pg" psql -X -v ON_ERROR_STOP=1 -U tachi -d tachi -Atc "$1"; }
sessions() {
    sql "select count(*) from pg_stat_activity where datname='tachi' and usename='tachi' and client_addr is not null"
}

gql() {
    printf '%s\n' "$1" | docker exec -i "$app" curl --disable --noproxy '*' -fsS -m "${2:-5}" \
        -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:4567/api/graphql
}
has_category() {
    gql "$Q_CAT" 2>/dev/null | jq -e --arg name "$1" '.data.categories.nodes | any(.name == $name)' >/dev/null
}
await_category() {
    i=0
    until has_category "$1"; do
        i=$((i + 1)); [ "$i" -lt 45 ] || fail "did not read category: $1"
        sleep 1
    done
}
create_category() {
    payload=$(jq -nc --arg name "$1" '{query:"mutation($name: String!) { createCategory(input: {name: $name}) { category { name } } }", variables:{name:$name}}')
    gql "$payload" | jq -e --arg name "$1" '.data.createCategory.category.name == $name' >/dev/null
}
await_app() {
    i=0
    until docker exec "$app" curl --disable --noproxy '*' -fsS -m 2 \
        http://127.0.0.1:4567/api/v1/settings/about 2>/dev/null | jq -e '.name == "Suwayomi-Server"' >/dev/null; do
        i=$((i + 1)); [ "$i" -lt 90 ] || fail 'Suwayomi identity endpoint not ready'
        sleep 1
    done
}
start_app() { # VOLUME SCHEMA POOL [docker options]
    volume=$1 schema=$2 pool=$3
    shift 3
    app=$run-$volume
    docker_run --detach --pull=never --name "$app" --label "$label" --network "$net" \
        --mount "type=volume,source=$run-$volume,target=/config" \
        -e PUID="$puid" -e PGID="$pgid" -e WEB_UI_ENABLED=false -e KCEF_ENABLED=false \
        -e UPDATE_INTERVAL=0 -e 'EXTENSION_STORES=[]' \
        -e DATABASE_TYPE=POSTGRESQL -e DATABASE_URL=postgresql://postgres:5432/tachi \
        -e DATABASE_USERNAME=tachi -e "DATABASE_SCHEMA=$schema" \
        -e "USE_HIKARI_CONNECTION_POOL=$pool" -e HIKARI_MAX_POOL_SIZE=3 "$@" "$image" >/dev/null
    await_app
}
stop_app() {
    docker stop -t 12 "$app" >/dev/null
    [ "$(docker inspect --format '{{.State.ExitCode}}:{{.State.OOMKilled}}' "$app")" = '0:false' ] ||
        fail 'application did not shut down cleanly'
}
jvm_pid() { docker exec "$app" s6-svstat -o pid /run/service/svc-tachidesk; }

assert_pool_limit() {
    # Hold the table lock while eight API queries contend for three connections.
    sql 'begin; lock table pooled.category in access exclusive mode; select pg_sleep(12); commit' > "$work/lock.log" &
    lock_pid=$!
    attempt=0
    until [ "$(sql "select count(*) from pg_locks where relation='pooled.category'::regclass and mode='AccessExclusiveLock' and granted")" = 1 ]; do
        attempt=$((attempt + 1)); [ "$attempt" -lt 20 ] || fail 'did not acquire test table lock'
        sleep 0.2
    done
    requests=
    for n in 1 2 3 4 5 6 7 8; do
        gql "$Q_CAT" 25 > "$work/request-$n.json" &
        requests="$requests $!"
    done
    at_limit=0
    for n in 1 2 3 4 5 6 7 8; do
        state=$(sql "select count(*) || ':' || count(*) filter (where wait_event_type='Lock') from pg_stat_activity where datname='tachi' and usename='tachi' and client_addr is not null")
        [ "${state%:*}" -le 3 ] || fail "pool exceeded three connections: $state"
        if [ "$state" = 3:3 ]; then at_limit=$((at_limit + 1)); fi
        sleep 0.4
    done
    [ "$at_limit" -ge 2 ] || fail 'pool did not sustain three blocked connections'
    wait "$lock_pid"
    for request in $requests; do wait "$request"; done
    jq -es --arg name pooled-fixture 'length == 8 and all(.data.categories.nodes | any(.name == $name))' \
        "$work"/request-*.json >/dev/null
}

await_pg
start_app pooled pooled true -e DATABASE_PASSWORD=wrong-fixture-credential \
    -e DATABASE_PASSWORD_FILE=/run/secrets/db-password \
    --mount "type=bind,source=$work/db-password,target=/run/secrets/db-password,readonly"
create_category pooled-fixture
[ "$(sql "select count(*) from pooled.category where name='pooled-fixture'")" = 1 ] || fail 'missing pooled-schema row'
[ "$(sql "select to_regclass('public.category') is null")" = t ] || fail 'category created in public schema'
pass 'PostgreSQL initialized the selected schema; file secret overrode the direct value'
assert_pool_limit
pass 'eight concurrent requests completed with the JDBC pool capped at three connections'

before=$(jvm_pid)
docker stop -t 12 "$pg" >/dev/null
if has_category pooled-fixture; then fail 'database read unexpectedly succeeded during the outage'; fi
docker start "$pg" >/dev/null
await_pg
await_category pooled-fixture
[ "$(jvm_pid)" = "$before" ] || fail 'JVM unexpectedly restarted during the database outage'
pass 'the same JVM read the saved category after a PostgreSQL restart'

stop_app
[ "$(sessions)" = 0 ] || fail 'database sessions remained after application stop'
docker stop -t 12 "$pg" >/dev/null
docker start "$app" >/dev/null
i=0
until docker logs "$app" 2>&1 | grep -F 'Failed to setup Database' >/dev/null; do
    i=$((i + 1)); [ "$i" -lt 60 ] || fail 'did not observe a startup database failure'
    sleep 1
done
docker start "$pg" >/dev/null
await_pg
await_category pooled-fixture
stop_app
pass 'clean shutdown released database sessions; restarting with PostgreSQL down recovered and retained the category'

DATABASE_PASSWORD="$pw" start_app direct unpooled false -e DATABASE_PASSWORD
create_category direct-fixture
[ "$(sql "select count(*) from unpooled.category where name='direct-fixture'")" = 1 ] || fail 'missing unpooled-schema row'
[ "$(sql "select count(*) from pooled.category where name='pooled-fixture'")" = 1 ] || fail 'original schema did not persist'
[ "$(sessions)" = 0 ] || fail 'JDBC sessions remained idle when pooling was disabled'
stop_app
pass 'direct credentials worked without a pool and a different schema left the original data intact'
