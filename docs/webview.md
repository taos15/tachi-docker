# WebView (KCEF)

Some extensions need a browser. Suwayomi provides one through KCEF, an embedded Chromium (CEF) that it downloads itself. The image contains no browser, only the libraries, fonts and virtual display (Xvfb) that the browser needs.

This page covers images built from the current repository with Suwayomi `v2.4.2539`; [published images](../README.md#published-image) and other releases may differ. For architectures, see [Platform support](storage-and-lifecycle.md#platform-support).

> [!WARNING]
> WebView is enabled by default and Chromium runs without its sandbox. Read [Security](#security) before you expose the server.

## Turn WebView on or off

Set `KCEF_ENABLED` to `false` or `true`, for example `-e KCEF_ENABLED=false` with `docker run`, or in Compose:

```yaml
services:
  tachidesk:
    environment:
      KCEF_ENABLED: "false"
```

Like other [environment variables](environment.md#how-settings-are-saved), it is saved to `server.conf` and applied at every start. You can also change the setting in the WebUI while the server runs.

With WebView disabled, the server downloads no browser and starts no Chromium process. Xvfb still runs, so that you can enable WebView without a restart. If you disable WebView on a running server, restart the container to stop browser processes that have already started. Disabling does not delete downloaded files.

External [solvers](compose.md#solver) are configured separately and do not need WebView.

## Browser download

Suwayomi downloads the browser when the server starts with WebView enabled and has no matching installation, or when you enable WebView. It does not wait for an extension to need it. Chromium processes start later, on first use.

The download needs:

- Outbound HTTPS to `api.github.com` and `cache-redirector.jetbrains.com`, including any host they redirect to.
- Free space in `/tmp` for the archive and in `/config` for the installation.

The server can report healthy while the download is still running. Follow the log:

| Log message | Meaning |
|---|---|
| `Downloading CEF from Github` | The download has started |
| `CEF will start once a webview needs it` | The installation is ready |
| `Failed to set up CEF` | Setup failed; the rest of the server keeps running |

After a failure, fix the cause, then restart the container. Turning the setting off and on is not a reliable retry.

The server does not check the download against a checksum.

## Files and reuse

Both directories are in the [data directory](storage-and-lifecycle.md#data-directory-selection), so `/config` backups include them:

| Path | Contents |
|---|---|
| `bin/kcef` | Downloaded browser |
| `cache/kcef` | Browser profile, including cookies and site storage |

Restarted and recreated containers reuse the installation. The server decides whether it matches by reading only the CEF version prefix in `bin/kcef/release`; it does not check the other files.

> [!IMPORTANT]
> When the version does not match, the server deletes `bin/kcef` before it downloads the replacement. After an upgrade or rollback that changes the version, WebView needs network access again, and a failed download leaves no usable installation.

To repair a damaged installation, stop the container, move `bin/kcef` out of the data directory, then start the container.

## One container per data directory

Run one container, with one server process, for each data directory. Do not share `cache/kcef` between data directories or with another browser.

The container takes an exclusive `flock` lock on the data directory and refuses to start the server if another holds it. The volume must support `flock`; do not rely on the lock across hosts on network storage. Older images and Suwayomi installations outside this image may not take the lock, so stop them yourself.

Chromium can leave `Singleton*` lock links in its profile even after a clean stop. These can block WebView in a replacement container. Before starting the server, the container removes recognized stale links when all of these are true:

- It holds the data directory lock and no browser process is running in the container.
- `cache/kcef` is not redirected through a symlink and is on the `/config` mount itself, not a separate mount.

Otherwise the links stay. If Chromium reports that the profile is still in use:

1. Stop every container and process that uses the profile.
2. [Back up](storage-and-lifecycle.md#back-up-and-restore) `/config` and, if separate, the profile's storage.
3. Move the `Singleton*` links out of the profile, then start one container.

## Security

The browser runs as the `PUID`/`PGID` user, the same as the server, and **without the Chromium sandbox**. A malicious page that exploits the browser can reach what the server can, including `/config` and the [passwords stored there](environment.md#passwords-and-secrets). The container boundary is the remaining isolation.

- Do not set `PUID` or `PGID` to `0`, which would run the server and browser with root's user or group ID.
- Enable [authentication](environment.md#supported-variables) before anyone else can reach the server. Without it, anyone who reaches the port can direct the browser to addresses that the container can access.
- The server accepts a WebView WebSocket upgrade with a foreign `Origin` when authentication is off or valid Basic credentials are supplied. If you expose WebView through a reverse proxy, restrict that route to your trusted origin. Keep WebView disabled if you do not need it.
- Enabling the sandbox with `-Djcef.use_sandbox=true` is not supported: it fails under Docker's default security settings.
- Do not add `--privileged`, extra capabilities or unconfined seccomp or AppArmor profiles to make it work.
- Do not share the display socket in `/tmp/.X11-unix` with the host or other containers. Xvfb listens on neither TCP nor the Linux abstract socket namespace.

## Services and shutdown

s6 supervises Xvfb (display `:99`) and Suwayomi. Xvfb starts after the data directory and settings are prepared, and Suwayomi waits for the display before Java starts. Both run as `PUID`/`PGID`.

Use `docker stop` so that the server can shut down Chromium and close its database. The [health check](storage-and-lifecycle.md#health-and-shutdown) does not test WebView.

## Java options

The image sets no heap or garbage collector options. Set them with `JAVA_TOOL_OPTIONS`, for example `-e JAVA_TOOL_OPTIONS=-Xmx1g`. A heap limit does not limit Chromium's memory; use a container memory limit for the total.

## Troubleshooting

| Symptom or message | Resolution |
|---|---|
| `Failed to set up CEF` | Check outbound access, GitHub API rate limits and free space, then [retry](#browser-download). |
| `Failed to start CEF` | Restart the container. If it persists, [repair the installation](#files-and-reuse). |
| `Xvfb did not become ready` | Check the earlier Xvfb messages in the log. |
| `/tmp/.X11-unix must be a root-owned directory` | Remove or correct the mount that replaces it; it needs owner `root:root` and mode `1777`. |
| `Cannot lock the data directory` or `Cannot lock the Suwayomi data directory` | See [One container per data directory](#one-container-per-data-directory). |
| Chromium reports the profile in use | Follow the [recovery steps](#one-container-per-data-directory). |
