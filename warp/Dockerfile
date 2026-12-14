FROM alpine:3.22
ARG TARGETARCH
WORKDIR /app
COPY assets.sha256 /tmp/assets.sha256
RUN set -eu; case "$TARGETARCH" in amd64|arm64) ;; *) exit 1;; esac; \
    apk add --no-cache ca-certificates; \
    asset="warp-plus_linux-${TARGETARCH}.zip"; \
    wget -O "$asset" "https://github.com/NullRoute-Lab/tor-docker-compose/releases/download/compose-assets-v1/$asset"; \
    grep -F "  $asset" /tmp/assets.sha256 | sha256sum -c -; \
    unzip -p "$asset" warp-plus >warp-plus; chmod 755 warp-plus; rm "$asset"
COPY --chmod=755 start.sh /app/start.sh
ENTRYPOINT ["/app/start.sh"]
