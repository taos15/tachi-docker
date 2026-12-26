# Storage, networking and lifecycle

This guide covers images built from the current repository; [published images](../README.md#published-image) may differ. Examples use the names from the [quick start](../README.md#quick-start).

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `PUID`, `PGID` | `911` | User and group ID that run the server |
| `TZ` | UTC | Time zone, such as `Europe/London` |
| `UMASK` | `022` | Permission mask for new files |
| `BIND_IP` | Saved setting, initially `0.0.0.0` | IPv4 listen address; saved when set |
| `BIND_PORT` | Saved setting, initially `4567` | Listen port, 1–65535; saved when set |
| `XDG_DATA_HOME` | Unset | [Custom data location](#custom-data-location) |

Server settings can also be set through [environment variables](environment.md), in the WebUI, or in `server.conf` while the container is stopped. A variable replaces the saved setting at every start, and the value stays after you remove the variable. The container disables automatic browser opening and the system tray.

For Docker Compose examples with H2, PostgreSQL, an optional solver and secret files, see [Compose deployments](compose.md).

## Network access

The `127.0.0.1:4567:4567` mapping limits access to the Docker host. Docker Engine older than 28.0.0 [can still expose such ports to the local network segment](https://docs.docker.com/engine/network/port-publishing/).

For LAN or public access, publish on the required host address. First enable authentication in the server settings, restrict access with a firewall or VPN, and use TLS over untrusted networks. WebView runs an unsandboxed browser; read [WebView security](webview.md#security).

If you change the listen port, change the container side of the mapping too. With bridge networking, a loopback `BIND_IP` is unreachable through a published port. With host networking, mappings do not apply; set `BIND_IP=127.0.0.1` to stay local.

## Storage

Mount persistent storage at `/config`, which must not be a symlink. The default data directory, `/config/.local/share/Tachidesk`, holds settings, the H2 database, extensions, logs, backups, the local source and downloads. It also holds the [WebView browser and profile](webview.md#files-and-reuse) in `bin/kcef` and `cache/kcef`.

Run only one container per data directory; see [the locking rules](webview.md#one-container-per-data-directory), which apply with WebView disabled too.

Backups, the local source and downloads can be moved in the server settings, including to volumes outside `/config`. Give `PUID`/`PGID` the required access and back up those volumes separately. The startup check rejects links from core files and built-in data directories to targets outside `/config`.

### Data directory selection

At startup the container looks for existing data in `/config`, the default directory and any custom directory, then logs `Using Suwayomi data directory ...`. It never moves data, and refuses to start if more than one location has data.

`/config` itself counts if it holds a database file or application state such as `extensions` or `settings`. A lone `/config/server.conf` does not: it is ignored with a warning when another location has data, and stops startup otherwise.

### Custom data location

`XDG_DATA_HOME` must be an absolute path at or below `/config`, without `..`; data goes in its `Tachidesk` subdirectory. If that is empty but another location has data, the existing data is used.

A selected custom directory (other than the default or `/config`) is recorded in `/config/.tachidesk-data-root` and reused even if you unset the variable. Startup stops if the variable points elsewhere, the record is invalid, or its directory is missing or lacks data that exists elsewhere.

To change locations, stop the container, [back up](#back-up-and-restore), move the data so only one location has it, and remove the record. Then start with the new setting.

## Back up and restore

These commands cover `/config`. If you use PostgreSQL, also [back up the database](compose.md#back-up-and-restore).

Stop the container, then archive the volume into the current directory:

```sh
docker stop tachidesk
docker run --rm \
  -v tachidesk-config:/config:ro -v "$PWD":/backup \
  alpine tar czf /backup/tachidesk-config.tar.gz -C /config .
```

If you are not upgrading, run `docker start tachidesk` after the archive succeeds. The archive can contain credentials; store it securely.

To restore, extract into a new, empty volume and recreate the container with it:

```sh
docker volume create tachidesk-restored
docker run --rm \
  -v tachidesk-restored:/config -v "$PWD":/backup:ro \
  alpine tar xzf /backup/tachidesk-config.tar.gz -C /config
```

For a bind mount, archive the host directory with ownership preserved.

`server.conf` stores passwords as plain text. A volume archive does not include secret files kept outside `/config`; back those up separately and protect them too.

## Upgrade

A newer server can migrate the database, so keep a backup and the previous image.

An installation without a saved `server.kcefEnabled = false` has [WebView](webview.md) enabled. It downloads the browser at startup if the installation is missing or its version does not match. To prevent this, set `KCEF_ENABLED=false` when you recreate the container.

1. Find the current mounts and environment with `docker inspect tachidesk`. Reuse the same `/config` storage. The output can include passwords.

   Check every variable against [`environment.tsv`](../root/app/suwayomi-server/environment.tsv), including aliases and `_FILE` variants. One that an older image ignored can now replace a saved setting or, if invalid, stop startup. `BIND_IP` and `BIND_PORT` values are now [saved to `server.conf`](environment.md#how-settings-are-saved), so removing them no longer restores the previous address or port.
2. Stop the container and [back up `/config`](#back-up-and-restore). Leave it stopped.
3. Update your checkout, keep the old image and build:

   ```sh
   docker tag "$(docker inspect --format '{{.Image}}' tachidesk)" tachi-docker:previous
   docker build --no-cache -t tachi-docker:local .
   ```

4. Run `docker rm tachidesk`, without `-v`, and recreate the container with the same storage and options.
5. Check the logged data directory and your library.

To roll back, run `tachi-docker:previous` with a volume restored from the backup.

> [!IMPORTANT]
> If the old container set `XDG_DATA_HOME`, keep it for the first start, or that directory is not checked. Move data outside `/config` to a path under it first. Older images changed ownership of `/config` recursively; this one does not, so correct ownership yourself if needed.

## Health and shutdown

The health check requests `/` on the server's listening ports and accepts 2xx, 3xx, 401, 403 and 404. Healthy means the HTTP listener responds, not that the database, sources, WebUI or WebView work.

Use `docker stop` or `docker compose stop` so the server can close its database.

## Troubleshooting

Check the log first. After an initialization error (`init-tachidesk-config:`), the container can stay running without a server.

```sh
docker logs --tail 100 tachidesk
```

Back up before you move data or change ownership.

| Symptom or message | Resolution |
|---|---|
| Conflicting data directories | Keep one; move the others out of `/config`'s data locations. |
| Lone `/config/server.conf` stops startup | Move it into the intended data directory, or aside if it is a sample. |
| `.tachidesk-data-root` or recorded directory error | Restore the recorded directory and matching `XDG_DATA_HOME`, or [change locations](#custom-data-location). |
| Path, symlink or file type refused | Put the expected directory or file under `/config` in place of the reported path. |
| `sets a data-location property` | Locate and back up the old data. Place it in a supported directory under `/config`, then remove `user.home` or `suwayomi.tachidesk.config.server.rootDir` from the Java option variables. |
| `abc (...) cannot ...` | Match `PUID`/`PGID` to the data owner, or fix host permissions, including parent directories. |
| `configure: Invalid <variable>` | Correct or remove the variable. See [accepted values](environment.md#supported-variables). |
| `configure: Cannot read <variable>_FILE` | Fix the path, or make the file readable by `PUID`/`PGID`. See [secrets](environment.md#passwords-and-secrets). |
| `configure: Cannot parse or resolve server.conf` | Back up, then fix the HOCON syntax, substitutions or includes. |
| `configure: Configuration validation timed out` | Check slow or unreachable includes and storage. |
| `configure: Cannot update server.conf safely` | Make `server.conf` and its directory writable and owned by `PUID`. |
| `configure: Cannot read or validate server.conf` | Check that the file and its includes are readable. With overrides set, save `server.conf` as UTF-8. |
| `configure: Cannot restrict permissions` (startup continues) | Check the file's owner, links and mode. See [existing `server.conf` files](environment.md#existing-serverconf-files). |
| Other `configure:` message | Follow the message. See [existing `server.conf` files](environment.md#existing-serverconf-files). |
| `Cannot lock` the data directory | Stop the other container that uses it, and check that the volume [supports `flock`](webview.md#one-container-per-data-directory). |
| WebView, CEF or Xvfb errors | See [WebView troubleshooting](webview.md#troubleshooting). |
| Unhealthy or unreachable | Check startup errors, the port mapping and `BIND_IP`. First start can take longer. |
| Older image exits with code 137 on stop | It can stall in shutdown without running out of memory. Back up and upgrade. |

## Platform support

The image targets `linux/amd64` and `linux/arm64`. [WebView](webview.md) is supported on `linux/amd64`. On `linux/arm64` it is not yet validated on native hardware; see the [WebView test](build.md#webview-test).
