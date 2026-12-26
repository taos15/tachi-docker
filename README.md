# tachi-docker

[Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server) is a manga reader server that runs Tachiyomi-compatible extensions. This image packages [preview releases](https://github.com/Suwayomi/Suwayomi-Server-preview/releases) on the [LinuxServer.io Ubuntu base image](https://github.com/linuxserver/docker-baseimage-ubuntu). It is a community project, not an official LinuxServer.io or Suwayomi image.

## Quick start

> [!IMPORTANT]
> Build the image below before using these examples. Older GHCR images may ignore environment overrides, including authentication and `KCEF_ENABLED`.

From the repository root:

```bash
docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-docker:local .
```

For an existing installation, read [Updating](#updating) first. Set `PUID` and `PGID` to your `id -u` and `id -g` (not `0`), then choose Compose or Docker CLI. Open <http://127.0.0.1:4567> after startup.

> [!WARNING]
> Suwayomi requires no login by default. These examples bind to loopback and disable WebView, which otherwise runs Chromium without a sandbox. Before exposing the server, [enable login](#secrets) and follow the [network and WebView precautions](#network-and-webview).

### Docker Compose

Save as `compose.yaml` and run `docker compose up -d`. The default database is H2.

```yaml
services:
  tachidesk:
    image: tachi-docker:local
    container_name: tachidesk
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=Etc/UTC
      - KCEF_ENABLED=false # set true to use WebView
    ports:
      - "127.0.0.1:4567:4567"
    volumes:
      - config:/config
    restart: unless-stopped
volumes:
  config:
    name: tachidesk-config
```

### Docker CLI

```bash
docker run -d \
  --name=tachidesk \
  -e PUID=1000 \
  -e PGID=1000 \
  -e TZ=Etc/UTC \
  -e KCEF_ENABLED=false \
  -p 127.0.0.1:4567:4567 \
  -v tachidesk-config:/config \
  --restart unless-stopped \
  tachi-docker:local
```

## Configuration

| Parameter | Function |
| --- | --- |
| `-p 127.0.0.1:4567:4567` | Web UI and API |
| `-v /config` | Settings, H2 database, extensions, logs, backups and downloads by default |
| `-e PUID=1000`, `-e PGID=1000` | User and group that run the server and own its data |
| `-e TZ=Etc/UTC` | Time zone |
| `-e UMASK=022` | Permission mask for new files |
| `-e KCEF_ENABLED=false` | Disable WebView |
| `-e AUTH_MODE=basic_auth` | Login mode: `none`, `basic_auth`, `simple_login` or `ui_login` |
| `-e AUTH_USERNAME=`, `-e AUTH_PASSWORD_FILE=` | Login credentials |
| `-e BIND_IP=`, `-e BIND_PORT=` | Listen address and port; match any port change in `-p` |
| `-e JAVA_TOOL_OPTIONS=-Xmx1g` | Java options; this example limits the heap, not Chromium |

[`environment.tsv`](root/app/suwayomi-server/environment.tsv) lists every server variable, its setting, accepted values and `_FILE` support. See the [upstream Docker reference](https://github.com/Suwayomi/Suwayomi-Server-docker#environment-variables) for what settings do.

A non-empty variable is saved to `server.conf` and overrides it at every start. Removing the variable does **not** restore the default; set the new value explicitly. Invalid values stop startup. Legacy `BASIC_AUTH_*` names still work, but use `AUTH_MODE=none` to disable authentication.

If a conflicting HOCON assignment or include prevents a safe update, startup stops without replacing `server.conf`. Set the value in the file and remove the environment override. If a password cannot be replaced without preserving the old inline assignment, remove that assignment before retrying.

## Secrets

Passwords are stored **in plain text** in `server.conf`, however supplied. Keep `/config` and backups private. Never put passwords or tokens in `DATABASE_URL` or other URLs, which may be logged.

To enable login, create a password file as the `PUID` user:

```bash
(
  set -eu
  password=$(openssl rand -hex 24)
  umask 077
  set -C
  mkdir -p secrets
  printf '%s\n' "$password" > secrets/auth_password
  test -s secrets/auth_password
)
```

Save this as `compose.override.yaml` and run `docker compose up -d`. Log in as `reader` with the password in that file:

```yaml
services:
  tachidesk:
    environment:
      - AUTH_MODE=basic_auth
      - AUTH_USERNAME=reader
      - AUTH_PASSWORD_FILE=/run/secrets/auth_password
    secrets:
      - auth_password
secrets:
  auth_password:
    file: ./secrets/auth_password
```

`AUTH_PASSWORD_FILE`, `SOCKS_PROXY_PASSWORD_FILE`, `DATABASE_PASSWORD_FILE` and `BASIC_AUTH_PASSWORD_FILE` override their direct variables. A missing or unreadable file stops startup; an empty one is ignored with a warning, so verify that login works.

LinuxServer's `FILE__` prefix also reads variables from files, for example `FILE__AUTH_USERNAME=/run/secrets/auth_username` (mount that file too). A missing `FILE__` source does not stop startup, so prefer `_FILE` for passwords.

### Network and WebView

Before LAN or public access, enable authentication, restrict access with a firewall or VPN, and use TLS. Docker Engine older than 28.0.0 [can expose loopback-published ports to the local network](https://docs.docker.com/engine/network/port-publishing/). Even with loopback publishing, pages in a browser on the Docker host can send requests to Suwayomi. Basic authentication does not check WebSocket `Origin`. If using a reverse proxy, restrict the WebView route to trusted origins and block direct access that would bypass it.

Suwayomi enables WebView (KCEF) by default unless you set `KCEF_ENABLED=false`. With it enabled, Suwayomi downloads Chromium at startup without verifying a checksum and runs it **without a sandbox** as `PUID`/`PGID`. A compromised browser process can access `/config`, including stored passwords. Do not use `--privileged` or unconfined security profiles. WebView needs HTTPS access to `api.github.com`, `cache-redirector.jetbrains.com` and their redirect hosts. Native ARM64 WebView has not yet been independently verified.

## Data Location

New data goes in `/config/.local/share/Tachidesk`. Existing data directly in `/config`, in that directory, or in `XDG_DATA_HOME/Tachidesk` is detected and reused without being moved. Startup stops if more than one location has data. `XDG_DATA_HOME` must be at or below `/config`; once a custom directory is used, it is recorded in `/config/.tachidesk-data-root` and reused even if you unset the variable.

Do not override `user.home` or `suwayomi.tachidesk.config.server.rootDir` through Java options or argument files. Run only one container per data directory.

## Updating

Server upgrades can migrate the database. H2 migrations may need outbound HTTPS (including `manticore-projects.com` and `repo1.maven.org`), even with WebView disabled.

1. Run `docker inspect tachidesk` and note the actual `/config` mount, other mounts, environment and options. The output can include passwords.
2. Run `docker stop tachidesk`. Back up the whole `/config` volume or directory and any data mounted elsewhere, preserving ownership. Dump PostgreSQL separately, with the database still running. Keep backups private and untouched.
3. Keep the old image, then update the checkout and build as in [Quick start](#quick-start):
   `docker tag "$(docker inspect -f '{{.Image}}' tachidesk)" tachi-docker:previous`
4. Recreate with the same storage and options: `docker compose up -d --force-recreate`, or `docker rm tachidesk` (without `-v`) followed by `docker run`.

Variables an earlier build ignored can now apply and persist, so review them. Earlier published builds also changed `/config` ownership recursively; this image does not. Keep any `XDG_DATA_HOME`, moving data kept outside `/config` under it first. To roll back, stop the new container, restore the backup into a new, empty volume and run that with `tachi-docker:previous` and the original options. For PostgreSQL, also restore the dump into a new database and point `DATABASE_URL` to it.

## PostgreSQL and Solvers

- **PostgreSQL:** set `DATABASE_TYPE=POSTGRESQL`, `DATABASE_URL=postgresql://postgresql:5432/suwayomi`, `DATABASE_USERNAME` and `DATABASE_PASSWORD_FILE`, adjusting the host and database. H2 data is **not** migrated.
- **FlareSolverr or Byparr:** run it on a private Docker network without a published port, then set `FLARESOLVERR_ENABLED=true` and `FLARESOLVERR_URL=http://solver:8191`. WebView is not required.

## Support

Use `docker logs -f tachidesk` for logs; configuration errors can leave the container running without a server. A healthy status means HTTP responds, not that the database or WebView works.

If Xvfb reports that display `99` is already active after a forced stop, recreate the container with the same `/config` mount rather than deleting files from the data volume.

Report image problems in [this repository](https://github.com/taos15/tachi-docker/issues). For the server and web UI, see the [Suwayomi troubleshooting wiki](https://github.com/Suwayomi/Suwayomi-Server/wiki/Troubleshooting).

## Building and publishing

Builds need BuildKit. Without `SUWAYOMI_RELEASE`, a build selects the latest preview; add `--no-cache` to fetch it again instead of reusing a cached download. The build verifies GitHub's SHA-256 when available, or checks the size and archive integrity for older assets without a digest.

The image targets `linux/amd64` and `linux/arm64`. The publication workflow uses `ghcr.io/taos15/tachi-docker` with `latest` and exact upstream tags such as `v2.4.2539`.

Leave the GitHub repository variable `KCEF_NATIVE_VALIDATED` unset until a maintainer has verified WebView rendering, shutdown with a browser open, restart, and offline reuse on **native AMD64 and ARM64**. Build and HTTP smoke tests do not replace that first-release check. After setting the variable to `true`, trusted build runs can publish to GHCR. Historical builds do not replace `latest`.

Run **Build container image** on the default branch to publish an exact upstream tag. For a failed publication, use **Re-run all jobs** so both architecture archives come from the same attempt.

## Credits and License

The packaging in this repository is licensed under the [Mozilla Public License 2.0](LICENSE). Variable compatibility follows [Suwayomi-Server-docker](https://github.com/Suwayomi/Suwayomi-Server-docker).

The packaged application, [Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server), is Copyright (C) Contributors to the Suwayomi project (MPL 2.0) and is a spiritual successor of [TachiWeb-Server](https://github.com/Tachiweb/TachiWeb-server). Upstream, its `AndroidCompat` module was originally developed by [@null-dev](https://github.com/null-dev) (Copyright 2019 Andy Bao and contributors), and it includes parts of Tachiyomi (Copyright 2015 Javier Tomás), both under [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0); upstream changes to both are MPL 2.0. The developer of the application has no affiliation with the content providers available through it.
