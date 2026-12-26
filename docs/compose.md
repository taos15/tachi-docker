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
cat > .env <<EOF
COMPOSE_PROJECT_NAME=tachi-h2
COMPOSE_FILE=compose.yaml
PUID=$(id -u)
PGID=$(id -g)
TZ=Etc/UTC
EOF
```

For another stack, change the first two lines:

| Stack | `COMPOSE_PROJECT_NAME` | `COMPOSE_FILE` |
|---|---|---|
| H2 | `tachi-h2` | `compose.yaml` |
| PostgreSQL | `tachi-pg` | `compose.yaml:postgres.yaml` |
| PostgreSQL and solver | `tachi-pg` | `compose.yaml:postgres.yaml:solver.yaml` |

You can also append `:solver.yaml` to the H2 stack, or `:auth-secret.yaml` to any stack. Create the secret files described under [PostgreSQL](#postgresql) or [Authentication secret](#authentication-secret), then start:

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

## PostgreSQL

Create the password file once, before the first start:

```sh
(umask 077; set -C; mkdir -p secrets && openssl rand -hex 24 > secrets/postgres_password)
```

Create it as the user whose IDs are in `PUID` and `PGID`. Compose keeps the host file's owner and mode: PostgreSQL reads the file as root at startup, and Tachidesk reads it as `PUID`/`PGID`. Git ignores `secrets/`.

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

## Authentication secret

Create a password file, as the `PUID` user:

```sh
(umask 077; set -C; mkdir -p secrets && openssl rand -hex 24 > secrets/auth_password)
```

Append `:auth-secret.yaml` to `COMPOSE_FILE`, then run `docker compose up -d`. Log in as `reader`, or your `TACHI_AUTH_USERNAME`, with the password in the file. The password is also stored as plain text in `/config`; see [Passwords and secrets](environment.md#passwords-and-secrets).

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

For an H2 stack, follow the [storage guide](storage-and-lifecycle.md#back-up-and-restore), using `docker compose stop` and `docker compose start` and the volume `<project>_config`, such as `tachi-h2_config`. To restore, run `docker compose -p <new-project> create`, extract into `<new-project>_config`, then set `COMPOSE_PROJECT_NAME` to the new name and run `docker compose up -d`.

A PostgreSQL stack keeps data in two volumes: `<project>_config` and `<project>_postgres-data`. Back up and restore them as a pair.

> [!CAUTION]
> `docker compose down -v` deletes the volumes. The archives contain credentials; store them securely.

Run these blocks from `examples/compose`. Set `project` to the `COMPOSE_PROJECT_NAME` in `.env`. Each block stops at the first error.

### Back up

```sh
(
  set -eu
  project=tachi-pg
  backup="$HOME/tachi-backup-$(date +%Y%m%d-%H%M%S)"
  grep -qx "COMPOSE_PROJECT_NAME=$project" .env
  docker volume inspect "${project}_config" "${project}_postgres-data" >/dev/null
  mkdir -m 700 "$backup"
  docker compose -p "$project" stop
  docker run --rm -v "${project}_config:/data:ro" -v "$backup:/backup" \
    alpine tar czf /backup/config.tar.gz -C /data .
  docker run --rm -v "${project}_postgres-data:/data:ro" -v "$backup:/backup" \
    alpine tar czf /backup/postgres-data.tar.gz -C /data .
  echo "Backup complete: $backup"
)
```

Continue only if it prints `Backup complete`; otherwise the archives are unusable. The stack stays stopped. Copy `.env`, `secrets/` and any override file to safe storage, then start it with `docker compose start`.

### Restore

Restore into a project name that has no volumes yet, with the same PostgreSQL major version. Set `backup` to the directory printed above:

```sh
(
  set -eu
  project=tachi-pg
  restored=tachi-restored
  backup="$HOME/tachi-backup-YYYYMMDD-HHMMSS"
  test -s "$backup/config.tar.gz"
  test -s "$backup/postgres-data.tar.gz"
  for volume in "${restored}_config" "${restored}_postgres-data"; do
    if docker volume inspect "$volume" >/dev/null 2>&1; then
      echo "$volume already exists" >&2
      exit 1
    fi
  done
  docker compose -p "$project" stop
  docker compose -p "$restored" create
  docker run --rm -v "${restored}_config:/data" -v "$backup:/backup:ro" \
    alpine tar xzf /backup/config.tar.gz -C /data
  docker run --rm -v "${restored}_postgres-data:/data" -v "$backup:/backup:ro" \
    alpine tar xzf /backup/postgres-data.tar.gz -C /data
  echo "Restore complete: $restored"
)
```

Only after it prints `Restore complete`, set `COMPOSE_PROJECT_NAME=tachi-restored` in `.env` and run `docker compose up -d`. If it fails after creating the volumes, do not start that project; retry with another name.

A newer server can migrate the database. Back up before rebuilding the image.
