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
> Suwayomi does not require a login by default. Read [Network access](docs/storage-and-lifecycle.md#network-access) before changing the port mapping.

[WebView](docs/webview.md) is enabled by default, so the server downloads a browser when it starts. To prevent this, add `-e KCEF_ENABLED=false` to `docker run`.

### Published image

`ghcr.io/taos15/tachi-docker` provides `latest` and per-release tags. A published image can lag behind this repository and may not behave as these documents describe. Build locally to get the current behavior.

## Documentation

| Document | Contents |
|---|---|
| [Compose examples](docs/compose.md) | H2, PostgreSQL, solver and secret-file stacks |
| [Storage, networking and lifecycle](docs/storage-and-lifecycle.md) | Configuration, backup, upgrade and troubleshooting |
| [WebView (KCEF)](docs/webview.md) | Browser download, files, security and recovery |
| [Build and maintenance](docs/build.md) | Release selection, image builds and publishing |
| [Contributing](CONTRIBUTING.md) | How to work on this repository |
| [Modernization plan](docs/modernization-plan.md) | Scope and progress |

For problems with this image, open an [issue](https://github.com/taos15/tachi-docker/issues). For server, extension or WebUI behavior, see the [Suwayomi troubleshooting wiki](https://github.com/Suwayomi/Suwayomi-Server/wiki/Troubleshooting) or ask on [Discord](https://discord.gg/DDZdqZWaHA).

## Credits

Suwayomi-Server is developed by the [Suwayomi project](https://github.com/Suwayomi) and is a spiritual successor of [TachiWeb-Server](https://github.com/Tachiweb/TachiWeb-server). The upstream server includes:

- The `AndroidCompat` module, originally developed by [@null-dev](https://github.com/null-dev) for TachiWeb-Server. Copyright 2019 Andy Bao and contributors, [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
- Parts of [Tachiyomi](https://github.com/tachiyomiorg/tachiyomi). Copyright 2015 Javier Tomás, Apache License 2.0.

Upstream changes to both are licensed under MPL 2.0.

## License

Copyright (C) Contributors to the Suwayomi project. Licensed under the [Mozilla Public License 2.0](LICENSE).

The developer of this application has no affiliation with the content providers available through it.
