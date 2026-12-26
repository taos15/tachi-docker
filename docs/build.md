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
4. Build both platforms, then run the [lifecycle test](#lifecycle-test) and the [WebView test](#webview-test), and check image decoding and encoding. [CI](#ci) runs both tests natively on each platform.

Security updates reach an image only through a rebuild. Ubuntu packages come from repositories that change over time, the base digest changes only when you edit `LSIO_BASE`, and nothing rebuilds a published release on a schedule. Rebuild locally with `--no-cache`; publishing a rebuild is a [manual run](#publication).

Keep the full `openjdk-25-jre`: CEF startup loads `libjawt.so`, which the headless package does not provide. Keep `xvfb` and the browser libraries and fonts. The image deliberately contains no browser; Suwayomi [downloads it](webview.md#browser-download).

## Tests

Run the offline checks from the repository root:

```sh
sh scripts/check-ci.sh
```

They need ShellCheck, actionlint (CI uses 1.7.12), Docker Compose, Python 3, Node.js, `jq`, `7z` and `sha256sum`. They run static checks, validate the Compose files, and test release selection, download validation, `latest` promotion, [upstream drift](#upstream-compatibility) detection and the publication archives against local test data. They start no containers.

The lifecycle, WebView, database and solver tests below run containers and need Docker on Linux. Run the lifecycle and WebView tests natively, not under emulation.

### Configuration test

[CI](#ci) runs this test on AMD64 with Java 25. Run it locally after changing [`Configure.java`](../root/app/suwayomi-server/Configure.java) or [`environment.tsv`](../root/app/suwayomi-server/environment.tsv), or when changing the Suwayomi release. It needs Python 3, a JDK that can run Java source files (such as 21 or 25) and a Suwayomi JAR, which you can copy from a built image.

> [!CAUTION]
> This command runs classes from the JAR on your host, so use only a JAR you trust. To check a preview release in an isolated container, use the [integration tests](#database-and-solver-integration-tests).

```sh
(
  set -eu
  dir=$(mktemp -d)
  id=
  trap 'if [ -n "$id" ]; then docker rm -v "$id" >/dev/null; fi; rm -rf -- "$dir"' EXIT
  id=$(docker create tachi-docker:local)
  docker cp "$id:/app/suwayomi-server/Suwayomi-Server.jar" "$dir/"
  python3 tests/test-config-env.py "$dir/Suwayomi-Server.jar"
)
```

Add `--java /path/to/java` to choose a JDK. The image runs Java 25, so a pass on another version does not verify the image's runtime.

[The test](../tests/test-config-env.py) covers all 51 server settings, legacy aliases, `_FILE` secrets, includes and rejected input. It does not start the server; use the [lifecycle test](#lifecycle-test) for runtime coverage, including `TZ` and LinuxServer `FILE__` handling. Run it as a non-root user, or the unreadable-secret case is skipped.

### Lifecycle test

[CI](#ci) runs this test on AMD64 and ARM64. Run it locally after changing startup, configuration, storage, permissions, networking or shutdown. It compares your working tree with a baseline image built from an earlier commit. Both images must contain the same Suwayomi release. CI's baseline is the Alpine-based commit below, so the test also covers data carried over to Ubuntu:

```sh
BASELINE_REF=b8e88e9e3da1dd7f196f745b169d437d44374688

git archive "$BASELINE_REF" |
  docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-ci:baseline - &&
  docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-ci:candidate . &&
  sh scripts/test-native-image.sh lifecycle
```

[The test](../tests/test-container-lifecycle.sh) uses disposable, network-isolated containers on the host's architecture (AMD64 or ARM64). It checks that existing H2 data survives, saved bind settings and a custom data directory persist, a failed configuration write leaves `server.conf` intact, secrets are read, health and process identity are correct, and the new image stops without being force-killed.

It does not cover published ports, flat data layouts, conflicting data directories or symlinks.

### WebView test

[CI](#ci) runs this test on AMD64 and ARM64. Run it locally after changing the base image, browser libraries, Xvfb, service startup or shutdown, or the packaged Suwayomi release. It needs Node.js 22 or newer without environment proxy support, and outbound access: every run [downloads the browser](webview.md#browser-download) from upstream, so results depend on those services.

```sh
docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-docker:local .
node tests/test-webview.cjs tachi-docker:local
```

[The test](../tests/test-webview.cjs) uses disposable containers and volumes. It checks that disabled WebView downloads and starts no browser, then downloads CEF, renders a local page, stops during an active WebView, and reuses the installation and H2 data after a restart and in a replacement container without outbound access. It does not cover enabling WebView on a running server, a CEF version change, redirected or separately mounted profiles, or external sites.

### Database and solver integration tests

Run these after changing database or solver configuration, startup or the packaged Suwayomi release:

```sh
docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-ci:candidate . &&
  sh scripts/test-native-image.sh integrations
```

Run it as a non-root user with `jq` and Python 3. It runs the [configuration test](#configuration-test) inside an isolated Java 25 container, then the PostgreSQL and solver tests in disposable containers that do not touch your deployment or its data. The PostgreSQL test checks database-backed application operations, including after a restart and an outage. The solver test uses a local HTTP fixture instead of a third-party site.

The script pulls digest-pinned JDK, Python, PostgreSQL, FlareSolverr and Byparr images, builds `tachi-ci:config-test`, and points the local version tags of the last three at the pinned images. See [Compose deployments](compose.md) for deployment examples.

## CI

[Regression validation](../.github/workflows/regression.yml) runs on pull requests and on demand. It has read-only repository permission and publishes nothing.

> [!IMPORTANT]
> Validate changes in a pull request before you merge them. A push to `main` can [publish an image](#publication).

To run the workflow manually, its file must be on the default branch ([GitHub requirement](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)):

```sh
gh workflow run regression.yml --ref REPLACE_WITH_BRANCH
```

It calls [Validate native images](../.github/workflows/validate.yml), which publication also uses:

| Job | Checks |
|---|---|
| Offline | `scripts/check-ci.sh` and `docker buildx build --check .` |
| Native AMD64 | Builds the baseline and candidate; runs the lifecycle, configuration, PostgreSQL, solver and WebView tests |
| Native ARM64 | Builds the baseline and candidate; runs the lifecycle and WebView tests |

The offline tests use local test data. The native jobs download the Suwayomi JAR, Ubuntu packages, test images and CEF, so upstream outages can fail them. CEF is downloaded live on every run.

Regression runs package `v2.4.2539` and check the JAR against a fixed SHA-256. Publication runs validate the release they are about to publish. The baseline and candidate must contain an identical JAR. To move the regression release, change `FIXTURE_RELEASE` and `FIXTURE_JAR_SHA256` together in `validate.yml`.

CI builds the [lifecycle baseline](#lifecycle-test) from a pinned commit, so that commit must stay reachable in Git history. If a squash or rebase would drop it, update the reference in the workflow and the example before you rely on CI.

## Upstream compatibility

[`upstream-compat.py`](../scripts/upstream-compat.py) compares upstream's environment variables, startup mappings, secret files, configuration reference and runtime requirements with [`environment.tsv`](../root/app/suwayomi-server/environment.tsv) and a [reviewed baseline](../tests/fixtures/upstream-compat.json). It reads upstream files as data and does not execute them.

```sh
# Offline: check the reviewed baseline against environment.tsv
python3 scripts/upstream-compat.py check tests/fixtures/upstream-compat.json

# Network: inspect current upstream sources for an exact preview release
tag=$(sh scripts/suwayomi-release.sh resolve) &&
  python3 scripts/upstream-compat.py live --tag "$tag" --output /tmp/upstream-observed.json
```

The reviewed baseline reports five `INFO` lines, which need no action:

| Variable | Upstream difference | Here |
|---|---|---|
| `BASIC_AUTH_ENABLED` | Also writes the removed `server.basicAuthEnabled` | [Legacy variables](environment.md#legacy-variables) |
| `BASIC_AUTH_USERNAME` | Also writes the removed `server.basicAuthUsername` | [Legacy variables](environment.md#legacy-variables) |
| `BASIC_AUTH_PASSWORD` | Also writes the removed `server.basicAuthPassword` | [Legacy variables](environment.md#legacy-variables) |
| `HIKARI_MAX_POOL_SIZE` | The README gives the default as `true` | A positive integer is required; the reviewed JAR's default is `6` |
| `SYNCYOMI_API_KEY` | Reads `SYNCYOMI_API_KEY_FILE` but writes no setting | [Ignored](environment.md#syncyomi) |

`live` reads the current default branch of [Suwayomi-Server-docker](https://github.com/Suwayomi/Suwayomi-Server-docker) and the JAR of the tag you give; the two are not a paired release. It needs `curl`, `jq`, `7z` and `sha256sum` to fetch them. `--output` must name a file that does not exist. The detector recognizes upstream's known source formats; it does not evaluate shell conditions or resolve HOCON substitutions.

| Exit | Meaning |
|---|---|
| `0` | No actionable differences; `INFO` lines may remain |
| `1` | Actionable drift, listed as `DRIFT` lines |
| `2` | A source could not be read or parsed, or a tool failed |

The [release checker](#publication) runs `live` for the latest release and dispatches no build on exit `1` or `2`. Other publication triggers do not run this comparison.

To handle drift:

1. Run `live` with `--output`, and review each difference against the upstream sources at the printed commit and tag.
2. Update the implementation and [environment reference](environment.md) as needed, and run the affected tests.
3. Copy the reviewed output over `tests/fixtures/upstream-compat.json` and review its diff. Do not accept a new baseline only to clear the failure.
4. Run `sh scripts/check-ci.sh` and the offline `check` command.

## Publication

> [!WARNING]
> These triggers can publish images to GHCR. Use a local build to test without publishing.

| Trigger | Suwayomi release |
|---|---|
| Push to `main` (skipped if only Markdown or `.github/` changed) | Upstream latest |
| Push of a `v*` tag | Upstream release with the same tag |
| `Upstream-release` dispatch | Release in the event payload |
| Manual run | `suwayomi_release` input, default `latest` |

`Upstream Release Checker` runs at 00:00 and 12:00 UTC, or manually. It first runs the [compatibility check](#upstream-compatibility), then dispatches a build if the latest upstream release has no GitHub release here.

A publication run:

1. Resolves an exact Suwayomi release.
2. Runs [validation](#ci) for it, and saves each platform's tested image archive with a record of the release, commit, run, attempt, image and JAR. The archive is checked before and after the tests.
3. Verifies both archives and that they contain the same JAR, assembles them without rebuilding, and pushes `ghcr.io/taos15/tachi-docker:<release>`.
4. Promotes that image's digest to `:latest` only if the release is still upstream latest. An older release gets only its version tag.
5. Creates a GitHub release if the tag has none. It is marked latest only if step 4 promoted the image **and** upstream still reports that release as latest; an older release therefore gets a non-latest GitHub release. Existing releases are not updated.

> [!IMPORTANT]
> If a validation job or the `publish` job fails, use **Re-run all jobs** or start a new run, not **Re-run failed jobs**. Publication accepts only archives from the current attempt, and re-running failed jobs does not rebuild a platform that passed. A new run or a full re-run resolves a `latest` request again, so it may select a newer release.

When changing workflows or scripts, preserve these guards: publishing only validated archives, the `tachi-image-publication` lock, the upstream rechecks, promotion by digest and failure on lookup errors.

The guards have limits:

- Rebuilding a release overwrites its version tag. Publication builds the candidate image without cache, so it fetches the JAR and Ubuntu packages again and the contents can differ. Pin an image digest for a fixed image.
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
