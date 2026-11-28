# Use alpine as the base image
FROM alpine:latest

ARG TARGETARCH

# Environment variables for package versions or configurations
ENV BUILD_PACKAGES="build-base openssl-dev ca-certificates wget curl git vim" \
    PACKAGES="tor lyrebird webtunnel meek snowflake sudo bash haproxy privoxy procps" \
    PYTHON_PACKAGES="python3 py3-requests py3-pysocks py3-stem py3-flask"

# Install build and runtime packages
RUN echo "https://dl-cdn.alpinelinux.org/alpine/edge/main/" >> /etc/apk/repositories && \
    echo "https://dl-cdn.alpinelinux.org/alpine/edge/community/" >> /etc/apk/repositories && \
    echo "https://dl-cdn.alpinelinux.org/alpine/edge/testing/" >> /etc/apk/repositories && \
    apk update && \
    apk add --no-cache $BUILD_PACKAGES $PACKAGES $PYTHON_PACKAGES && \
    update-ca-certificates

COPY conjure.sha256 /tmp/conjure.sha256
RUN set -eu; \
    case "${TARGETARCH:-$(apk --print-arch)}" in \
        amd64|x86_64) arch=amd64 ;; \
        arm64|aarch64) arch=arm64 ;; \
        *) echo "Unsupported Conjure architecture" >&2; exit 1 ;; \
    esac; \
    cd /tmp; asset="conjure-client-linux-${arch}-musl"; \
    wget -O "$asset" "https://github.com/NullRoute-Lab/tor-conjure/releases/download/v0.1.0-arm1/$asset"; \
    grep -F "  $asset" conjure.sha256 | sha256sum -c -; \
    chmod 0755 "$asset"; mv "$asset" /usr/bin/conjure-client

# Set up application directory
WORKDIR /usr/src/app

# Install multitor
ARG MULTITOR_REV=77103fb2d1cf5a3181c75a601f1bfc241cec3625
RUN git init . && git remote add origin https://github.com/NullRoute-Lab/multitor.git && \
    git fetch --depth 1 origin "$MULTITOR_REV" && git checkout --detach FETCH_HEAD && \
    test "$(git rev-parse HEAD)" = "$MULTITOR_REV"
RUN chmod +x setup.sh && \
    ./setup.sh install && \
    # Create log folders required by multitor
    mkdir -p /var/log/multitor/privoxy/ && \
    # Modify HAProxy template to listen on all interfaces within the container
    # Ensure the path to templates/haproxy-template.cfg is correct relative to WORKDIR
    sed -i 's/127.0.0.1:16379/0.0.0.0:16379/g' templates/haproxy-template.cfg

# Copy the startup script
COPY startup.sh /usr/local/bin/startup.sh
RUN chmod +x /usr/local/bin/startup.sh

LABEL io.github.nullroute-lab.multitor.reload="hup"

# Expose the default HAProxy port
EXPOSE 16379

# Set the entrypoint to the startup script
CMD ["/usr/local/bin/startup.sh"]
