FROM alpine:3.22
ARG TARGETARCH
WORKDIR /app
COPY assets.sha256 release.txt /tmp/
RUN set -eu; \
    case "${TARGETARCH:-$(apk --print-arch)}" in \
        amd64|x86_64) arch=x86_64 ;; \
        arm64|aarch64) arch=aarch64 ;; \
        *) echo "Unsupported Aether architecture" >&2; exit 1 ;; \
    esac; \
    cd /tmp; asset="aether-linux-${arch}-musl.tar.gz"; \
    wget -T 40 -O "$asset" "https://github.com/NullRoute-Lab/tor-docker-compose/releases/download/$(cat release.txt)/$asset"; \
    grep -F "  $asset" assets.sha256 | sha256sum -c -; \
    if [ "$(cat release.txt)" = compose-assets-v1 ]; then tar -xzf "$asset" -C /app aether; else tar -xzf "$asset" -C /app; fi; test -x /app/aether; rm "$asset"
ENTRYPOINT ["/app/aether"]
