ARG LSIO_BASE=ghcr.io/linuxserver/baseimage-alpine:3.25@sha256:3f24289803ab07ed1a6326031e1580dd8ee3770b0f4731d3b75e3549805202fa

FROM --platform=$BUILDPLATFORM ${LSIO_BASE} AS artifact
RUN apk add --no-cache 7zip
COPY scripts/suwayomi-release.sh /tmp/suwayomi-release.sh
ARG SUWAYOMI_RELEASE=latest
RUN sh /tmp/suwayomi-release.sh download "$SUWAYOMI_RELEASE" /out/Suwayomi-Server.jar

FROM ${LSIO_BASE}
# Suwayomi processes JPEGs; Alpine's headless package omits libjavajpeg.
RUN apk add --no-cache openjdk25-jre

LABEL maintainer="taos15" \
      org.opencontainers.image.title="tachi-docker" \
      org.opencontainers.image.authors="https://github.com/taos15" \
      org.opencontainers.image.url="https://github.com/taos15/tachi-docker/pkgs/container/tachi-docker" \
      org.opencontainers.image.source="https://github.com/taos15/tachi-docker" \
      org.opencontainers.image.description="Suwayomi Server on LinuxServer.io Alpine" \
      org.opencontainers.image.licenses="MPL-2.0"

COPY --from=artifact /out/Suwayomi-Server.jar /app/suwayomi-server/Suwayomi-Server.jar
COPY root/ /

EXPOSE 4567
VOLUME /config
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s CMD ["/bin/sh", "/usr/local/bin/tachidesk-healthcheck"]
