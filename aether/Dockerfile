FROM alpine:3.22
ARG TARGETARCH
WORKDIR /app
COPY assets.sha256 /tmp/assets.sha256
RUN set -eu; \
    case "${TARGETARCH:-$(apk --print-arch)}" in \
        amd64|x86_64) arch=x86_64 ;; \
        arm64|aarch64) arch=aarch64 ;; \
        *) echo "Unsupported Aether architecture" >&2; exit 1 ;; \
    esac; \
    cd /tmp; asset="aether-linux-${arch}-musl.tar.gz"; \
    wget -O "$asset" "https://github.com/NullRoute-Lab/tor-docker-compose/releases/download/compose-assets-v1/$asset"; \
    grep -F "  $asset" assets.sha256 | sha256sum -c -; \
    tar -xzf "$asset" -C /app; test -x /app/aether; rm "$asset"
ENTRYPOINT ["/app/aether"]
