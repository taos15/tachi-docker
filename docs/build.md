# Build and maintain tachi-docker

Run these commands from the repository root. The image builds on LinuxServer.io Alpine and uses its `/init`, `abc` user, and s6-overlay services. The packaged server listens on port `4567` by default, and the deployment mount remains `/config`.

## Select a Suwayomi preview release

```sh
# Resolve the current preview with no stale download layer.
docker build --no-cache -t tachi-docker:local .

# Pin a specific upstream preview release (example).
docker build --build-arg SUWAYOMI_RELEASE=v2.4.2539 -t tachi-docker:local .

# Resolve before building so caching follows the concrete tag (requires curl and jq).
release=$(sh scripts/suwayomi-release.sh resolve) &&
  docker build --build-arg SUWAYOMI_RELEASE="$release" -t tachi-docker:local .
```

Omitting `SUWAYOMI_RELEASE`, leaving it empty, or setting it to `latest` selects the GitHub `latest` release from [Suwayomi-Server-preview](https://github.com/Suwayomi/Suwayomi-Server-preview/releases), not from the stable server repository. The preview project publishes these releases without GitHub's prerelease flag. Docker can cache the download step when the argument stays `latest`; use one of the refresh commands above to query upstream again. An explicit release selects the exact upstream asset, not whichever release is current at build time. The Alpine packages are installed from the pinned base's Alpine branch, not a frozen package snapshot.

The build requires exactly one uploaded `Suwayomi-Server-<tag>.jar` at the expected URL. It checks the reported size, GitHub's SHA-256 digest when present, ZIP integrity, and the executable manifest. The verified `v2.4.2539` preview has a GitHub digest but no separate upstream checksum or signature asset. A missing API digest is reported; it does not bypass size and archive validation. `7zip` is only in the artifact stage: Info-ZIP rejected the authentic ZIP64 release, even though its SHA-256 matched. The image contains the JAR at `/app/suwayomi-server/Suwayomi-Server.jar`; it no longer stages it in `/build` or moves it at startup. Existing `/config` mounts do not need to change for this build update. Take a backup before changing Suwayomi versions, since the server itself may migrate its database.

`docker compose -f devCompose.yml build` uses the same Dockerfile. Set `SUWAYOMI_RELEASE` in the invoking environment (or use `build --no-cache` for a fresh automatic selection). The obsolete source-building `devDockerfile` is no longer a separate build path.

On GitHub Actions, `main` and an unspecified or `latest` manual input resolve automatically. An upstream dispatch uses its release payload; a push of a `v*` Git tag requests that exact upstream tag. CI passes that concrete tag to both target builds, so a new tag invalidates the JAR download layer. Rebuilds of the same tag may reuse its cached JAR.

The workflow-level `tachi-image-publication` lock covers build, promotion, and GitHub release creation. Queue order is not version order. The build pushes the exact version tag first; immediately before promoting its index digest to `:latest`, the workflow re-reads upstream and skips promotion if the tag is no longer current. The release job also rechecks before marking a GitHub release as latest, including on a release-only retry. A release that appears after the final check is handled by a subsequent run; the check and registry write are not atomic with upstream. These safeguards apply to runs using this workflow revision, not reruns pinned to an older workflow definition or writes outside this workflow. To repair a stale `:latest`, rerun the current release using the updated workflow; the checker skips an upstream tag that already has a local GitHub release.

## Update the LinuxServer base pin

1. Find the latest stable numbered [LinuxServer Alpine](https://github.com/linuxserver/docker-baseimage-alpine) release and inspect its published index:

   ```sh
   docker buildx imagetools inspect ghcr.io/linuxserver/baseimage-alpine:3.25
   ```

2. Confirm it contains `linux/amd64` and `linux/arm64`. Use the **top-level index digest**, not either architecture's child digest or an attestation. Update the version and digest together in `LSIO_BASE` at the top of `Dockerfile`. The current pin is `3.25@sha256:3f24289803ab07ed1a6326031e1580dd8ee3770b0f4731d3b75e3549805202fa` (Alpine 3.25.1 on the tested image).
3. Read the intervening Alpine release notes ([3.22](https://wiki.alpinelinux.org/wiki/Release_Notes_for_Alpine_3.22.0), [3.23](https://wiki.alpinelinux.org/wiki/Release_Notes_for_Alpine_3.23.0), [3.24](https://wiki.alpinelinux.org/wiki/Release_Notes_for_Alpine_3.24.0), [3.25](https://wiki.alpinelinux.org/wiki/Release_Notes_for_Alpine_3.25.0)) and LinuxServer base changes. The 3.21→3.25 jump includes apk-tools v3, `/usr` merge changes, and s6-overlay 3.2.1.0→3.2.3.2. Neither `/init` nor the application service graph was replaced. Check Java availability in Alpine's community repository on both architectures. Upstream Docker uses Java 25; this image uses the full Alpine `openjdk25-jre` because `openjdk25-jre-headless` omitted native JPEG support in testing.
4. Build both platforms without publishing and inspect the export. Smoke-test Java, image encoding/decoding, HTTP, `abc` identity, `PUID`/`PGID`, `UMASK`, `TZ`, startup and stop on a disposable config mount. Compare against the previous image using the same server release.

   ```sh
   docker buildx build --builder "$MULTIARCH_BUILDER" --platform linux/amd64,linux/arm64 \
     --build-arg SUWAYOMI_RELEASE=v2.4.2539 --output type=oci,dest=tachi-local.oci .
   ```

## Checkpoint 1 evidence and limitations

- AMD64 automatic build and explicit AMD64/ARM64 OCI export passed; the export contains both platforms. Java 25 and PNG/JPEG/GIF round trips passed on both (ARM64 under BuildKit/QEMU). Real Suwayomi/H2 returned HTTP 200 under AMD64 s6 and in an emulated ARM64 Java smoke test. Native ARM64 s6 lifecycle was not tested.
- AMD64 verified `abc`, custom ownership, umask, time zone and H2. The new image reopened `/config/.local/share/Tachidesk` from a disposable old-image volume with the same server release; no container-level data migration was added or run. Both before and after the upgrade, s6 readiness checked the wrong port and early stop could reach the Docker timeout (exit 137). Storage normalization, headless settings and lifecycle work belong to Checkpoint 2. The server's CEF downloads are separate from the packaged JAR; KCEF functionality has not been established.
- `sh tests/test-suwayomi-release.sh` runs offline with Python 3, `jq`, `7z`, and `sha256sum`. It checks automatic and explicit selection and rejects bad metadata, failed transfers, and invalid JARs. A real nonexistent upstream tag also failed at lookup. Workflows were checked locally, not run against GHCR or GitHub Releases.
- `sh tests/test-promote-latest.sh` runs offline with `jq` and substitutes upstream and registry commands to cover out-of-order and retried promotion, historical releases, upstream changes mid-build, failed lookups and registry errors.
