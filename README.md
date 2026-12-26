# tachi-docker

A container image for [Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server), a manga reader server that runs [Tachiyomi](https://tachiyomi.org/) extensions. Suwayomi is independent software, not a fork of Tachiyomi.

The image is built on [LinuxServer.io Ubuntu](https://github.com/linuxserver/docker-baseimage-ubuntu) 26.04 (Resolute) and packages a release from [Suwayomi-Server-preview](https://github.com/Suwayomi/Suwayomi-Server-preview/releases).

## Quick start

> [!IMPORTANT]
> For an existing installation, follow [Upgrade](docs/storage-and-lifecycle.md#upgrade) instead.

From the repository root:

```sh
# --no-cache fetches the current preview release
docker build --no-cache -t tachi-docker:local .

docker run -d \
  --name tachidesk \
  --restart unless-stopped \
  -e PUID=1000 \
  -e PGID=1000 \
  -e TZ=Etc/UTC \
  -p 127.0.0.1:4567:4567 \
  -v tachidesk-config:/config \
  tachi-docker:local
```

Open <http://127.0.0.1:4567>. Set `PUID` and `PGID` to the output of `id -u` and `id -g` for the user that should own the data. To pin a release, see [Choose a Suwayomi release](docs/build.md#choose-a-suwayomi-release).

> [!WARNING]
> Suwayomi does not require a login by default. Publishing on `127.0.0.1` limits direct access to the Docker host, but web pages open in a browser on that host can still make requests. [Enable authentication](docs/compose.md#authentication-secret), disable WebView if you do not need it, and read [Network access](docs/storage-and-lifecycle.md#network-access) before changing the port mapping.

[WebView](docs/webview.md) is enabled by default, so the server downloads a browser when it starts. To prevent this, add `-e KCEF_ENABLED=false` to `docker run`.

### Published image

`ghcr.io/taos15/tachi-docker` provides `latest` and one tag for each packaged preview release, named like the upstream tag. A published image can lag behind this repository and may not behave as these documents describe. Build locally to get the current behavior.

## Differences from the official image

The official image is built by [Suwayomi-Server-docker](https://github.com/Suwayomi/Suwayomi-Server-docker).

| | Official image | tachi-docker |
|---|---|---|
| Base and users | `tini` and a `suwayomi` user | [LinuxServer.io](https://docs.linuxserver.io/general/running-our-containers/) s6-overlay, with `PUID`, `PGID`, `UMASK` and [`FILE__` secrets](docs/environment.md#linuxserver-file__-variables) |
| Data | `/home/suwayomi/.local/share/Tachidesk` | [Under `/config`](docs/storage-and-lifecycle.md#data-directory-selection) |
| Server releases | Stable and preview | Preview only |
| Architectures | AMD64, ARM64 and others | [AMD64 and ARM64](docs/storage-and-lifecycle.md#platform-support) |
| Configuration | Edits matching lines in `server.conf` | Parses and validates it, adds missing keys and [stops on invalid values](docs/environment.md#how-settings-are-saved) |
| Old settings | Writes the old `basicAuth*` keys | Maps [legacy variables](docs/environment.md#legacy-variables) to their replacements; ignores [SyncYomi](docs/environment.md#syncyomi) |
| WebView browser | Included in the image | [Downloaded at startup](docs/webview.md#browser-download) |
| JVM tuning | Sets memory options | [Sets none](docs/storage-and-lifecycle.md#java-options) |

## Documentation

| Document | Contents |
|---|---|
| [Compose examples](docs/compose.md) | H2, PostgreSQL, solver and secret-file stacks |
| [Environment variables](docs/environment.md) | Server settings, precedence and secrets |
| [Storage, networking and lifecycle](docs/storage-and-lifecycle.md) | Data layout, backup, upgrade and troubleshooting |
| [WebView (KCEF)](docs/webview.md) | Browser download, files, security and recovery |
| [Build and maintenance](docs/build.md) | Release selection, image builds, tests and publishing |
| [Contributing](CONTRIBUTING.md) | How to work on this repository |

For problems with this image, open an [issue](https://github.com/taos15/tachi-docker/issues). For server, extension or WebUI behavior, see the [Suwayomi troubleshooting wiki](https://github.com/Suwayomi/Suwayomi-Server/wiki/Troubleshooting) or ask on [Discord](https://discord.gg/DDZdqZWaHA).

## Credits

Suwayomi-Server is developed by the [Suwayomi project](https://github.com/Suwayomi) and is a spiritual successor of [TachiWeb-Server](https://github.com/Tachiweb/TachiWeb-server). The upstream server includes:

- The `AndroidCompat` module, originally developed by [@null-dev](https://github.com/null-dev) for TachiWeb-Server. Copyright 2019 Andy Bao and contributors, [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
- Parts of [Tachiyomi](https://github.com/tachiyomiorg/tachiyomi). Copyright 2015 Javier Tomás, Apache License 2.0.

Upstream changes to both are licensed under MPL 2.0.

## License

Copyright (C) Contributors to the Suwayomi project. Licensed under the [Mozilla Public License 2.0](LICENSE).

The developer of this application has no affiliation with the content providers available through it.
