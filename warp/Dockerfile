FROM alpine:3.22
ARG TARGETARCH
WORKDIR /app
COPY assets.sha256 release.lock /tmp/
RUN set -eu; case "$TARGETARCH" in amd64|arm64) ;; *) exit 1;; esac; \
    apk add --no-cache ca-certificates; \
    read -r version tag </tmp/release.lock; \
    echo "$version" | grep -Eq '^1\.[0-9]+\.[0-9]+$'; \
    if [ "$version" = 1.2.6 ]; then test "$tag" = compose-assets-v1; \
    else test "$tag" = "compose-assets-warp-$version"; fi; \
    binary="warp-plus_linux-${TARGETARCH}"; asset="$binary.zip"; \
    wget -T 45 -O "$asset" "https://github.com/NullRoute-Lab/tor-docker-compose/releases/download/$tag/$asset"; \
    grep -F "  $asset" /tmp/assets.sha256 | sha256sum -c -; \
    unzip -p "$asset" warp-plus >"$binary"; \
    grep -F "  $binary" /tmp/release.lock | sha256sum -c -; \
    mv "$binary" warp-plus; chmod 755 warp-plus; rm "$asset"
COPY --chmod=755 start.sh /app/start.sh
ENTRYPOINT ["/app/start.sh"]
