ARG LSIO_BASE=ghcr.io/linuxserver/baseimage-ubuntu:resolute@sha256:18482e8b0c807b3fbcf43194be124d1d08da1b02f5997c68f81fad30e77668e7

FROM --platform=$BUILDPLATFORM ${LSIO_BASE} AS artifact
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends 7zip curl jq \
    && rm -rf /var/lib/apt/lists/*
ARG SUWAYOMI_RELEASE=latest
ARG SUWAYOMI_SHA256
COPY scripts/suwayomi-release.sh /tmp/suwayomi-release.sh
RUN sh /tmp/suwayomi-release.sh download "$SUWAYOMI_RELEASE" /out/Suwayomi-Server.jar

FROM ${LSIO_BASE}
# Use the full JRE. Suwayomi downloads its own CEF when enabled; provide the
# native runtime dependencies and fonts without embedding browser binaries.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        openjdk-25-jre net-tools xvfb \
        libxss1 libxext6 libxrender1 libxcomposite1 libxdamage1 libxkbcommon0 libxtst6 libxcursor1 \
        libglib2.0-0t64 libnss3 libdbus-1-3 libpango-1.0-0 libcairo2 libasound2t64 \
        libatk-bridge2.0-0t64 libcups2t64 libdrm2 libgbm1 libegl1 \
        fonts-arphic-ukai fonts-arphic-uming fonts-ipafont-mincho fonts-ipafont-gothic fonts-unfonts-core \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 1777 /tmp/.X11-unix

LABEL maintainer="taos15" \
      org.opencontainers.image.title="tachi-docker" \
      org.opencontainers.image.authors="https://github.com/taos15" \
      org.opencontainers.image.url="https://github.com/taos15/tachi-docker/pkgs/container/tachi-docker" \
      org.opencontainers.image.source="https://github.com/taos15/tachi-docker" \
      org.opencontainers.image.description="Suwayomi Server on LinuxServer.io Ubuntu" \
      org.opencontainers.image.licenses="MPL-2.0"

COPY --from=artifact /out/Suwayomi-Server.jar /app/suwayomi-server/Suwayomi-Server.jar
COPY root/ /

EXPOSE 4567
VOLUME /config
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s CMD ["/bin/sh", "/usr/local/bin/tachidesk-healthcheck"]
