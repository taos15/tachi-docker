# Contributing

This repository packages the [Suwayomi Server preview](https://github.com/Suwayomi/Suwayomi-Server-preview) on LinuxServer.io Ubuntu. Participation is covered by the [code of conduct](CODE_OF_CONDUCT.md).

## Report an issue

[Open an issue](https://github.com/taos15/tachi-docker/issues/new/choose) for image, startup, build or documentation problems. Report server or WebUI bugs that also happen outside this image to [Suwayomi](https://github.com/Suwayomi/Suwayomi-Server/issues), and extension bugs to the extension's maintainer. Remove private information from logs and configuration.

## Make a change

Keep each pull request to one change. Preserve existing `/config` data and LinuxServer conventions (`/init`, `abc`, `PUID`/`PGID`, s6-overlay). Image files are in `root/`, release logic in `scripts/`, and tests in `tests/`. For documentation, follow [AGENTS.md](AGENTS.md).

## Try it in a disposable container

With Docker Compose:

```sh
docker compose -f devCompose.yml up --detach --build
docker compose -f devCompose.yml ps      # wait for "healthy"
docker compose -f devCompose.yml logs
```

Open <http://localhost:3001>. The port is published on `127.0.0.1` only; read [Network access](docs/storage-and-lifecycle.md#network-access) before you change that. Then clean up:

```sh
docker compose -f devCompose.yml down --volumes
```

> [!CAUTION]
> `down --volumes` deletes the check's data. Do not add your real `/config` to `devCompose.yml`.

## Verify your change

Run the [offline checks](docs/build.md#tests) for any change. Open a pull request and wait for [CI](docs/build.md#ci) before merging.

| You changed | Run or read |
|---|---|
| Release selection or promotion | [Offline checks](docs/build.md#tests) |
| Environment mappings or configuration handling | [Configuration test](docs/build.md#configuration-test), [upstream compatibility](docs/build.md#upstream-compatibility) |
| `Dockerfile` or base image | [Platform builds](docs/build.md#build-for-both-platforms), [base updates](docs/build.md#update-the-base-image) |
| Startup, storage, permissions, networking or shutdown | [Lifecycle test](docs/build.md#lifecycle-test) |
| WebView, Xvfb or browser libraries | [WebView test](docs/build.md#webview-test) |
| Database or solver configuration | [Database and solver integration tests](docs/build.md#database-and-solver-integration-tests) |
| Workflows | [CI](docs/build.md#ci), [publication guards](docs/build.md#publication) |

Server and WebUI development happens upstream, in [Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server) and [Suwayomi-WebUI](https://github.com/Suwayomi/Suwayomi-WebUI).
