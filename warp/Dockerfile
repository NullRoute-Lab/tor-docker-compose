# Use a lightweight Debian image as the base
FROM debian:bookworm-slim

ARG TARGETARCH

# Install necessary dependencies for warp-plus and tun2socks
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    unzip \
    iproute2 \
    iptables \
    wget \
    bash \
    ca-certificates \
    dnsutils \
    && rm -rf /var/lib/apt/lists/*

# Set the working directory
WORKDIR /app

COPY assets.sha256 /tmp/assets.sha256
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in amd64|arm64) ;; *) echo "Unsupported WARP architecture" >&2; exit 1 ;; esac; \
    for asset in "tun2socks-linux-${arch}.zip" "warp-plus_linux-${arch}.zip"; do \
        curl -fsSL "https://github.com/NullRoute-Lab/tor-docker-compose/releases/download/compose-assets-v1/$asset" -o "$asset"; \
        grep -F "  $asset" /tmp/assets.sha256 | sha256sum -c -; \
        unzip -o "$asset"; rm "$asset"; \
    done; \
    mv "tun2socks-linux-${arch}" /usr/local/bin/tun2socks

# Make the binaries executable
RUN chmod +x warp-plus /usr/local/bin/tun2socks

# Copy the startup script
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh

# Expose the warp-plus SOCKS5 proxy port
EXPOSE 8086

# Run the startup script
CMD ["/app/start.sh"]