# Environment variables

At each start, the container writes the variables you set to `server.conf` in the [data directory](storage-and-lifecycle.md#data-directory-selection), then starts Suwayomi. This guide covers images built from the current repository; [published images](../README.md#published-image) may differ.

## Supported variables

[`environment.tsv`](../root/app/suwayomi-server/environment.tsv) is the complete list. Each row names a variable, the `server.conf` key it sets, its type, its validation rule and any `_FILE` variant. It covers 52 primary variables: `TZ` and 51 server settings, followed by legacy aliases and an ignored SyncYomi entry. `TZ` is handled by LinuxServer and is not written to `server.conf`.

For what each setting does, see the [upstream Docker reference](https://github.com/Suwayomi/Suwayomi-Server-docker#environment-variables). Where its accepted values or defaults differ, `environment.tsv` and your server release apply. For [`PUID`, `PGID`, `UMASK` and `XDG_DATA_HOME`](storage-and-lifecycle.md#configuration), see the storage guide.

| Type or rule | Accepted value |
|---|---|
| `bool` | `true` or `false`, in lower case |
| `int`, `decimal` | A number in the rule's range: `1:20` is 1 to 20, `0:*` adds no upper limit, `0\|6:*` is 0 or at least 6. `int` values must also fit a 32-bit signed integer |
| `enum` | One of the listed names, in any case; saved in upper case |
| `ipv4` | An IPv4 address |
| `duration` | Such as `5m`, `1h 30m`, `60d` or `PT5M` |
| `logsize` | Bytes, or a number with `KB`, `MB` or `GB` (`kb`, `mb`, `gb`) |
| `time` | 24-hour `HH:MM` |
| `socksport` | 1 to 65535 |
| `array`, `object` | A HOCON list or map; JSON also works. `include` is not allowed |

`EXTENSION_STORES` entries must be non-empty strings. Each `DOWNLOAD_CONVERSIONS` entry must be a map with a non-empty `target` string. `compressionLevel` (a number from 0 to 1), `callTimeout` and `connectTimeout` (durations) and `headers` (a map of strings) are optional; other properties are kept.

## How settings are saved

- A variable with a non-empty value replaces the saved setting at every start. This also replaces changes made to that setting in the WebUI.
- Removing a variable, or setting it to an empty string, leaves the last saved value. It does not restore the default. This includes `BIND_IP` and `BIND_PORT`.
- A list or map replaces the whole saved value. `[]` or `{}` clears it.
- A new installation starts from the reference configuration in the installed server, with automatic browser opening and the system tray disabled.
- In an existing `server.conf`, other values are kept and missing keys that you set are added.

An invalid value stops startup and leaves `server.conf` unchanged. See [Troubleshooting](storage-and-lifecycle.md#troubleshooting).

## Example

Save this as `compose.env.yaml` in [`examples/compose`](../examples/compose). It replaces the `auth-secret.yaml` overlay when you also want to set download and update options:

```yaml
services:
  tachidesk:
    environment:
      AUTH_MODE: basic_auth
      AUTH_USERNAME: reader
      AUTH_PASSWORD_FILE: /run/secrets/auth_password
      DOWNLOAD_AS_CBZ: "true"
      UPDATE_INTERVAL: "0" # disables automatic library updates
      EXTENSION_STORES: '["https://example.com/index.min.json"]'
      DOWNLOAD_CONVERSIONS: |
        {
          "image/webp" = { target = "image/jpeg", compressionLevel = 0.8 }
        }
    secrets:
      - auth_password

secrets:
  auth_password:
    file: ./secrets/auth_password
```

Replace the example store URL, [create `secrets/auth_password`](compose.md#password-files) and [set up `.env`](compose.md#start-a-stack). Append `:compose.env.yaml` to `COMPOSE_FILE`, then run:

```sh
docker compose up -d
```

Quote booleans and numbers in YAML. In a Compose file, write a literal `$` as `$$`.

See [Compose deployments](compose.md) for PostgreSQL and FlareSolverr-compatible solvers. SOCKS settings are saved the same way; the integration tests do not exercise a SOCKS proxy.

## Passwords and secrets

> [!WARNING]
> Passwords are stored as plain text in `server.conf`, whichever way you supply them. Protect `/config` and its [backups](storage-and-lifecycle.md#back-up-and-restore).

> [!CAUTION]
> Never put a password or token in `DATABASE_URL` or any other URL, or in a setting that is not a password field. The server can write these values to its logs, for example when a setting changes. Use `DATABASE_USERNAME` and `DATABASE_PASSWORD_FILE` for database credentials. Check logs, especially with `DEBUG=true`, before sharing them.

### `_FILE` variables

`AUTH_PASSWORD_FILE`, `SOCKS_PROXY_PASSWORD_FILE`, `DATABASE_PASSWORD_FILE` and `BASIC_AUTH_PASSWORD_FILE` name a file that holds the password.

- The `_FILE` variable wins over the direct variable.
- Trailing line feeds are removed; other characters, including spaces and carriage returns, are kept.
- The file must be a readable UTF-8 regular file, at most 128 KiB. The user set by `PUID`/`PGID` reads it. Compose file secrets keep the host file's ownership and permissions.
- A missing or unreadable file stops startup.
- A file that is empty, or holds only line feeds, logs `configure: Ignoring empty <variable>_FILE.` and startup continues. The saved password stays, or a legacy alias applies; the direct variable is not used. On a fresh installation with no other password configured, authentication can be left with an empty password. Make sure the file is not empty, and test login: a healthy container does not show that it works.

### LinuxServer `FILE__` variables

LinuxServer's `FILE__NAME=/path` sets `NAME` from a file before the settings are written, so it works with any variable in the table, for example `FILE__AUTH_PASSWORD`. Prefer `_FILE` for passwords:

- A missing `FILE__` source does **not** stop startup. LinuxServer logs `cannot find secret` and the variable keeps its previous value, if any. The server can then start with an old password.
- The secret becomes an environment variable inside the container.
- One trailing line feed is removed; other line feeds and carriage returns are kept. A file that holds only a line feed leaves the variable unset, so, like an empty value, it sets nothing.
- `_FILE` overrides a value supplied through `FILE__`.

## Legacy variables

| Variable | Effect |
|---|---|
| `BASIC_AUTH_ENABLED=true` | Sets the authentication mode to `BASIC_AUTH`. `false` sets nothing |
| `BASIC_AUTH_USERNAME` | Sets the authentication username |
| `BASIC_AUTH_PASSWORD`, `BASIC_AUTH_PASSWORD_FILE` | Set the authentication password |

The matching `AUTH_MODE`, `AUTH_USERNAME` and `AUTH_PASSWORD` settings take precedence.

To disable authentication, set `AUTH_MODE=none`. `BASIC_AUTH_ENABLED=false` leaves a saved `server.basicAuthEnabled = true` in place, and the server's migration can then enable authentication again. This differs from the upstream image, which changes an existing `basicAuthEnabled` line to `false`.

When you override the authentication mode, username, password or extension stores, the matching old `basicAuth*` or `extensionRepos` key is removed from `server.conf`, or masked with `null` if it comes from an include, so that the server's migration cannot overwrite your value. Other configuration migrations are left to the server.

## SyncYomi

`SYNCYOMI_API_KEY` and `SYNCYOMI_API_KEY_FILE` are ignored with a warning, and the file is not read. SyncYomi is now configured per user and has no `server.conf` key.

For `KCEF_ENABLED`, see [WebView](webview.md#turn-webview-on-or-off).

## Existing `server.conf` files

The container checks `server.conf` at every start, even when no variables are set. Includes work as they do in Suwayomi, including files, URLs and classpath resources. A missing file or classpath include is skipped unless it uses `required(...)`. A malformed include or a refused URL connection stops startup either way. During this check only, each URL connection or read is limited to 3 seconds, and the whole check to 20 seconds, after which startup stops. These limits do not apply to the running server.

**Without overrides**, the container does not rewrite an existing file, so a symlinked, hard-linked or differently owned file that the server can use still starts. A regular file (not a symlink) with permissions beyond `0600` is restricted to `0600` when that is safe; stricter modes are kept. If the file is hard-linked or its mode cannot be changed, the container logs `Cannot restrict permissions` and continues. Protect such a file yourself.

**With overrides**, the file must be valid UTF-8. If it has to be rewritten, it must be a regular file owned by the `PUID` user that can be replaced in place. A symlinked `server.conf` is refused whenever an override is set. Rewriting a hard-linked file or a single-file bind mount is also refused; mount the data directory instead.

The container's writes keep comments and includes and never modify included files. Suwayomi can rewrite `server.conf` itself, for example when an upgrade adds or migrates settings. That can change formatting and comments, or copy included values into the file. Its migration may not handle substitutions (`${...}`) in `server.*` settings, so use literal values for them.

An interrupted start can leave `.server.conf-*.conf` files in the data directory. They can contain passwords; delete them while the container is stopped.
