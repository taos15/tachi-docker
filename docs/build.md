# Build and maintain tachi-docker

Run these commands from the repository root. For runtime behavior, see [Storage, networking and lifecycle](storage-and-lifecycle.md) and [Environment variables](environment.md).

## Choose a Suwayomi release

Builds need Docker with BuildKit. `SUWAYOMI_RELEASE` selects a release from [Suwayomi-Server-preview](https://github.com/Suwayomi/Suwayomi-Server-preview/releases), not the stable server repository. Use an exact tag; `latest`, empty or unset selects the release GitHub marks latest there.

```sh
# Latest preview, without cached layers
docker build --no-cache -t tachi-docker:local .

# Exact release
docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-docker:local .

# Resolve first so caching follows the actual tag (needs curl and jq)
release=$(sh scripts/suwayomi-release.sh resolve) &&
  docker build --build-arg SUWAYOMI_RELEASE="$release" -t tachi-docker:local .
```

With `latest`, Docker can reuse a cached download after upstream publishes a new release. `devCompose.yml` also reads `SUWAYOMI_RELEASE` from your environment. Ubuntu packages are not pinned to a snapshot.

The build requires exactly one uploaded `Suwayomi-Server-<tag>.jar` at the expected URL. It checks size, GitHub's SHA-256 digest when supplied, ZIP integrity and the `Main-Class` entry. A missing digest is reported, and no signature is verified. Keep `7zip` as the archive checker: Info-ZIP can reject the ZIP64 JAR.

> [!CAUTION]
> A different Suwayomi release may migrate its database. Back up `/config` before running one against existing data.

## Build for both platforms

Multi-platform output needs a suitable builder, plus [emulation or a native node](https://docs.docker.com/build/building/multi-platform/) for a foreign architecture.

```sh
docker buildx create --name tachi-multiarch --driver docker-container --bootstrap

docker buildx build --builder tachi-multiarch \
  --platform linux/amd64,linux/arm64 \
  --build-arg SUWAYOMI_RELEASE=v2.4.2539 \
  --output type=oci,dest=/tmp/tachi-docker.oci.tar .
```

This publishes nothing. A successful build does not show that either image runs correctly.

## Update the base image

`LSIO_BASE`, at the top of `Dockerfile`, pins the LinuxServer Ubuntu release name and index digest.

1. Inspect the [LinuxServer Ubuntu image](https://github.com/linuxserver/docker-baseimage-ubuntu/releases) for the release you want:

   ```sh
   docker buildx imagetools inspect ghcr.io/linuxserver/baseimage-ubuntu:resolute
   ```

2. Confirm `linux/amd64` and `linux/arm64` are listed. Update the release name and the **top-level index digest** together, not a platform or attestation digest.
3. Read the LinuxServer changes, and for a new Ubuntu release its release notes ([26.04](https://documentation.ubuntu.com/release-notes/26.04/)). Check package names on both platforms, s6 services, `FILE__` handling and the tools the scripts use (`curl`, `netstat`, `s6-svstat`, `flock`, `findmnt`, `pgrep`).
4. Build both platforms, then run the [lifecycle test](#lifecycle-test) and the [WebView test](#webview-test), and check image decoding and encoding.

Keep the full `openjdk-25-jre`: CEF startup loads `libjawt.so`, which the headless package does not provide. Keep `xvfb` and the browser libraries and fonts. The image deliberately contains no browser; Suwayomi [downloads it](webview.md#browser-download).

## Tests

```sh
sh tests/test-suwayomi-release.sh  # needs python3, jq, 7z, sha256sum
sh tests/test-promote-latest.sh    # needs jq
```

These offline tests cover release selection, download validation and `latest` promotion. CI runs both before building; a failure blocks publication.

### Configuration test

CI does not run this test. Run it after changing [`Configure.java`](../root/app/suwayomi-server/Configure.java) or [`environment.tsv`](../root/app/suwayomi-server/environment.tsv), or when changing the Suwayomi release. It needs Python 3, a JDK that can run Java source files (such as 21 or 25) and a Suwayomi JAR, which you can copy from a built image:

```sh
id=$(docker create tachi-docker:local) &&
  docker cp "$id:/app/suwayomi-server/Suwayomi-Server.jar" /tmp/Suwayomi-Server.jar
docker rm "$id"

python3 tests/test-config-env.py /tmp/Suwayomi-Server.jar
```

Add `--java /path/to/java` to choose a JDK. The image runs Java 25, so a pass on another version does not verify the image's runtime.

[The test](../tests/test-config-env.py) covers all 51 server settings, legacy aliases, `_FILE` secrets, includes and rejected input. It does not start the server; use the [lifecycle test](#lifecycle-test) for runtime coverage, including `TZ` and LinuxServer `FILE__` handling. Run it as a non-root user, or the unreadable-secret case is skipped.

### Lifecycle test

CI does not run this test. Run it before merging changes to startup, configuration, storage, permissions, networking or shutdown. It needs Linux and Docker, and compares your working tree with a baseline from a Git ref before your change. Build both with the same Suwayomi release:

```sh
BASELINE_REF=REPLACE_WITH_PRE_CHANGE_REF

git archive "$BASELINE_REF" |
  docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-docker:baseline - &&
  docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-docker:candidate . &&
  sh tests/test-container-lifecycle.sh tachi-docker:candidate tachi-docker:baseline
```

Using disposable, network-isolated `linux/amd64` containers, it checks that existing H2 data survives, `BIND_IP` and `BIND_PORT` values persist after the variables are removed, health and process identity are correct, and the new image stops without being force-killed.

It does not cover ARM64 runtime behavior, published ports or alternative data locations (`XDG_DATA_HOME`, flat layouts, conflicts and symlinks).

### WebView test

Publication CI does not run this test; the manual ARM64 workflow below does. Run it after changing the base image, browser libraries, Xvfb, service startup or shutdown, or the packaged Suwayomi release. It needs Node.js 22 or newer and Docker on native Linux (not emulation), with outbound access to [download the browser](webview.md#browser-download).

```sh
docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-docker:local .
node tests/test-webview.cjs tachi-docker:local
```

[The test](../tests/test-webview.cjs) uses disposable containers and volumes. It checks that disabled WebView downloads and starts no browser, then downloads CEF, renders a local page, stops during an active WebView, and reuses the installation and H2 data after a restart and in a replacement container without outbound access. It does not cover enabling WebView on a running server, a CEF version change, redirected or separately mounted profiles, or external sites.

For `linux/arm64`, the [Native ARM64 WebView validation](../.github/workflows/kcef-arm64.yml) workflow builds and runs the same test on a GitHub-hosted ARM64 runner. It is manual, has read-only repository permission and publishes nothing. GitHub requires the workflow file on the default branch before you can [run it](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow):

```sh
gh workflow run kcef-arm64.yml --ref REPLACE_WITH_BRANCH
```

### Database and solver integration tests

Run these after changing database or solver configuration, startup or the packaged Suwayomi release. They start disposable Docker containers; they do not use your deployment or its data. Build `tachi-docker:local` first, and fetch the test images:

```sh
docker pull postgres:17.12-alpine
docker pull ghcr.io/flaresolverr/flaresolverr:v3.5.2
docker pull ghcr.io/thephaseless/byparr:3.1.1
sh tests/test-database-integration.sh tachi-docker:local
python3 tests/test-solver-integration.py tachi-docker:local
```

Use the [lifecycle test](#lifecycle-test) for the default H2 database. Run the PostgreSQL test as a non-root user on Linux with `jq`; it checks database-backed application operations, including after a restart and an outage. The solver test needs Python 3 and uses a local HTTP fixture rather than a third-party site. See [Compose deployments](compose.md) for deployment examples.

## Publication

> [!WARNING]
> These triggers can publish images to GHCR. Use a local build to test without publishing.

| Trigger | Suwayomi release |
|---|---|
| Push to `main` (skipped if only Markdown or `.github/` changed) | Upstream latest |
| Push of a `v*` tag | Upstream release with the same tag |
| `Upstream-release` dispatch | Release in the event payload |
| Manual run | `suwayomi_release` input, default `latest` |

`Upstream Release Checker` runs at 00:00 and 12:00 UTC, or manually, and dispatches a build if the latest upstream release has no GitHub release here.

A publication run:

1. Runs both offline tests.
2. Pushes a two-platform `ghcr.io/taos15/tachi-docker:<release>` image.
3. Promotes that build's digest to `:latest` only if the release is still upstream latest.
4. Creates a GitHub release if the tag has none. It is marked latest only if step 3 promoted the image **and** upstream still reports that release as latest. Existing releases are not updated.

When changing workflows or scripts, preserve these guards: the `tachi-image-publication` lock, the upstream rechecks, promotion by digest and failure on lookup errors.

The guards have limits:

- Rebuilding a release overwrites its version tag and can reuse the cached JAR and Ubuntu packages. Pin an image digest for a fixed image.
- Queue order is not version order.
- Upstream can change between the final check and the registry write. A later run handles the new release.
- Reruns of older workflow definitions and writes from elsewhere bypass the current guards.

To repair a stale `:latest`, manually run the current upstream release using the current workflow. The release checker will not dispatch one that already has a GitHub release.

## Troubleshooting

| Symptom | Action |
|---|---|
| `could not fetch metadata` | Check the tag, GitHub access and API rate limit |
| `expected one uploaded JAR` | Check the upstream release assets |
| Size, SHA-256 or archive error | Retry; if it persists, check the upstream asset. Do not bypass validation |
| `exec format error` | Use a native node or set up emulation |
