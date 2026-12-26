# Compose examples

The files in [`examples/compose`](../examples/compose) combine into one stack:

| File | Adds |
|---|---|
| [`compose.yaml`](../examples/compose/compose.yaml) | Tachidesk with the default H2 database; required in every stack |
| [`postgres.yaml`](../examples/compose/postgres.yaml) | PostgreSQL 17 |
| [`solver.yaml`](../examples/compose/solver.yaml) | A FlareSolverr-compatible solver |
| [`auth-secret.yaml`](../examples/compose/auth-secret.yaml) | Login, with the password read from a file |

Only Tachidesk publishes a port, on `127.0.0.1`. PostgreSQL and the solver are reachable only inside the Compose network. See [Network access](storage-and-lifecycle.md#network-access) before exposing Tachidesk.

## Start a stack

> [!WARNING]
> Do not add `postgres.yaml` to an installation that already uses H2. PostgreSQL starts empty, and nothing converts or copies the H2 data. Use a new project name.

Build the image from the repository root, then go to the examples:

```sh
docker build --no-cache -t tachi-docker:local .
cd examples/compose
```

Create `.env`. It selects the files and the project name for later `docker compose` commands in this directory:

```sh
(
  set -C
  cat > .env <<EOF
COMPOSE_PROJECT_NAME=tachi-h2
COMPOSE_FILE=compose.yaml
PUID=$(id -u)
PGID=$(id -g)
TZ=Etc/UTC
EOF
)
```

The block keeps an existing `.env`. For another stack, change the first two lines:

| Stack | `COMPOSE_PROJECT_NAME` | `COMPOSE_FILE` |
|---|---|---|
| H2 | `tachi-h2` | `compose.yaml` |
| PostgreSQL | `tachi-pg` | `compose.yaml:postgres.yaml` |
| PostgreSQL and solver | `tachi-pg` | `compose.yaml:postgres.yaml:solver.yaml` |

You can also append `:solver.yaml` to the H2 stack, or `:auth-secret.yaml` to any stack. Create the [password files](#password-files) your stack needs, then start:

```sh
docker compose up -d
```

Open <http://127.0.0.1:4567>.

The project name prefixes the volume names, such as `tachi-h2_config`, so differently named projects do not share data. These stacks do not use the `tachidesk-config` volume from the [quick start](../README.md#quick-start).

Optional `.env` settings:

| Variable | Default | Purpose |
|---|---|---|
| `TACHI_PORT` | `4567` | Host port; the address stays `127.0.0.1` and the container port stays `4567` |
| `TACHI_IMAGE` | `tachi-docker:local` | Tachidesk image |
| `SOLVER_IMAGE` | `ghcr.io/thephaseless/byparr:3.1.1` | Solver image |
| `TACHI_AUTH_USERNAME` | `reader` | Login name with `auth-secret.yaml` |

## Password files

Create each file once, before the first start, as the user whose IDs are in `PUID` and `PGID`. Set `name` to `postgres_password` for PostgreSQL or `auth_password` for login:

```sh
(
  set -eu
  name=postgres_password
  umask 077
  set -C
  mkdir -p secrets
  password=$(openssl rand -hex 24)
  printf '%s\n' "$password" > "secrets/$name"
  test -s "secrets/$name"
  echo "Created secrets/$name"
)
```

The block never overwrites an existing file. If it fails after creating a new file, delete that empty or partial file and run it again. Do not start a stack with an empty password file.

Compose keeps the host file's owner and mode: PostgreSQL reads its file as root at startup, and Tachidesk reads files as `PUID`/`PGID`. Git ignores `secrets/`.

## PostgreSQL

After startup, list the tables Suwayomi created in the `suwayomi` schema:

```sh
docker compose exec postgresql psql -U suwayomi -d suwayomi -c '\dt suwayomi.*'
```

`suwayomi` is the database's bootstrap superuser. Keep this PostgreSQL service dedicated to this stack.

### Change the database password

The PostgreSQL container reads the password file at every start, but sets the database password only when it initializes an empty data volume. Editing the file therefore does not change the password of an existing database.

1. Set the new password in the database:

   ```sh
   docker compose exec postgresql psql -U suwayomi -d suwayomi -c '\password suwayomi'
   ```

2. Put the same password in `secrets/postgres_password`.
3. Recreate Tachidesk:

   ```sh
   docker compose up -d --force-recreate tachidesk
   ```

## Solver

`solver.yaml` runs [Byparr](https://github.com/ThePhaseless/Byparr) and points Tachidesk at it. To use [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) instead, add this to `.env` and run `docker compose up -d`:

```sh
SOLVER_IMAGE=ghcr.io/flaresolverr/flaresolverr:v3.5.2
```

Byparr 3.1.1 performs only `GET` requests and ignores sessions, so `FLARESOLVERR_SESSION_NAME` and `FLARESOLVERR_SESSION_TTL` have no effect with it. All `FLARESOLVERR_*` settings are listed in [environment variables](environment.md#supported-variables).

Tachidesk starts without waiting for the solver to be ready, so early solver requests can fail. The example disables the solver image's health check (Byparr's visits an external site); a running container does not show that the solver works.

The solver runs its own browser and loads the addresses it is given. Do not publish its port, and attach only trusted containers to the stack's network.

## Authentication secret

Create `secrets/auth_password` with the [password file block](#password-files). Append `:auth-secret.yaml` to `COMPOSE_FILE`, then run `docker compose up -d`. Log in as `reader`, or your `TACHI_AUTH_USERNAME`, with the password in the file. The password is also stored as plain text in `/config`; see [Passwords and secrets](environment.md#passwords-and-secrets).

## Turn a feature off

Settings from these files are [saved in `server.conf`](environment.md#how-settings-are-saved). Removing a file from `COMPOSE_FILE` does not undo them. Set the opposite value in your own override file:

| Removed file | Set on `tachidesk` |
|---|---|
| `solver.yaml` | `FLARESOLVERR_ENABLED: "false"` |
| `auth-secret.yaml` | `AUTH_MODE: none` |
| `postgres.yaml` | `DATABASE_TYPE: H2` |

For example, save this as `override.yaml`:

```yaml
services:
  tachidesk:
    environment:
      FLARESOLVERR_ENABLED: "false"
```

Replace `solver.yaml` with `override.yaml` in `COMPOSE_FILE`, then remove the unused container:

```sh
docker compose up -d --remove-orphans
```

Changing the database type switches databases without moving data between them.

## Back up and restore

These blocks are for the volumes in the sample files, under their default `<project>_<volume>` names: `config` at `/config` and, with PostgreSQL, `postgres-data` at `/var/lib/postgresql/data`. Back up renamed or external volumes separately. Restore with the same `.env` and `secrets/`, CPU architecture, PostgreSQL version (or a later patch of that major), and Tachidesk image.

> [!CAUTION]
> The archives contain credentials; store them securely. Directories that an override file mounts from the host are not included.

Run the blocks from `examples/compose`. Set `project` to the `COMPOSE_PROJECT_NAME` in `.env`. Each block stops at the first error and does not overwrite an earlier backup or existing volumes.

### Back up

The Tachidesk container must exist, running or stopped. If you removed it, verify that the original volumes still exist before recreating it with the same project name and Compose files. `docker compose create` can create missing volumes, which would leave nothing to back up.

```sh
(
  set -eu
  project=tachi-h2
  backup="$HOME/tachi-backup-$(date +%Y%m%d-%H%M%S)"
  grep -qx "COMPOSE_PROJECT_NAME=$project" .env
  names=$(docker compose -p "$project" config --volumes)
  test -n "$names"
  config=$(docker compose -p "$project" config)
  printf '%s\n' "$names" | while read -r name; do
    printf '%s\n' "$config" | grep -qx "    name: ${project}_${name}"
    docker volume inspect "${project}_${name}" >/dev/null
  done
  id=$(docker compose -p "$project" ps -aq tachidesk)
  mounted=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/config"}}{{.Name}}{{end}}{{end}}' "$id")
  test "$mounted" = "${project}_config"
  mkdir -m 700 "$backup"
  docker compose -p "$project" stop
  printf '%s\n' "$names" | while read -r name; do
    docker run --rm -v "${project}_${name}:/data:ro" -v "${backup}:/backup" \
      alpine tar czf "/backup/${name}.tar.gz" -C /data .
  done
  echo "Backup complete: $backup"
)
```

Continue only if it prints `Backup complete`; otherwise the archives are unusable. The stack stays stopped. Copy `.env`, `secrets/` and any override file to safe storage, then run `docker compose start`.

### Restore

The restore creates a separate project and leaves the original as it is, running or stopped. So that the copy cannot write to the original's files, the block also stops if an override mounts a host directory; take that mount out of `COMPOSE_FILE` first. Set `backup` to the directory printed above:

```sh
(
  set -eu
  restored=tachi-restored
  backup="$HOME/tachi-backup-YYYYMMDD-HHMMSS"
  names=$(docker compose -p "$restored" config --volumes)
  test -n "$names"
  config=$(docker compose -p "$restored" config)
  if printf '%s\n' "$config" | grep -q 'type: bind'; then
    echo "Remove host directory mounts before restoring" >&2
    exit 1
  fi
  printf '%s\n' "$names" | while read -r name; do
    printf '%s\n' "$config" | grep -qx "    name: ${restored}_${name}"
    test -s "$backup/${name}.tar.gz"
    if docker volume inspect "${restored}_${name}" >/dev/null 2>&1; then
      echo "${restored}_${name} already exists" >&2
      exit 1
    fi
  done
  docker compose -p "$restored" create
  printf '%s\n' "$names" | while read -r name; do
    docker run --rm -v "${restored}_${name}:/data" -v "${backup}:/backup:ro" \
      alpine tar xzf "/backup/${name}.tar.gz" -C /data
  done
  echo "Restore complete: $restored"
)
```

If it fails after creating the volumes, do not start that project; retry with another name. After it prints `Restore complete`, check the copy on a free port, so that the original can keep running:

```sh
TACHI_PORT=4568 docker compose -p tachi-restored up -d
```

The copy is a working server and runs scheduled tasks.

To switch to the copy, stop both projects (`docker compose -p <name> stop`), set `COMPOSE_PROJECT_NAME=tachi-restored` in `.env` and run `docker compose up -d`. To discard it instead, run `docker compose -p tachi-restored down -v`; check the project name first, because `-v` deletes its volumes.

## Upgrade

A newer server can migrate the database. [Back up](#back-up), then keep the old image and rebuild:

```sh
(
  set -eu
  id=$(docker compose ps -aq tachidesk)
  docker tag "$(docker inspect --format '{{.Image}}' "$id")" tachi-docker:previous
  docker build --no-cache -t tachi-docker:local ../..
  TACHI_IMAGE=tachi-docker:local docker compose up -d
)
```

If `.env` sets `TACHI_IMAGE`, change it to `tachi-docker:local` too, or a later `docker compose up` goes back to the old image.

To roll back, stop the upgraded stack, set `TACHI_IMAGE=tachi-docker:previous` in `.env`, then [restore](#restore) the backup and start the copy. See [Upgrade](storage-and-lifecycle.md#upgrade) for changes that affect existing installations.
