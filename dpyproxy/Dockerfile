FROM python:3.11

# Prevents Python from writing pyc files.
ENV PYTHONDONTWRITEBYTECODE=1

# Keeps Python from buffering stdout and stderr to avoid situations where
# the application crashes without emitting any logs due to buffering.
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY assets.sha256 /tmp/assets.sha256
RUN set -eu; \
    cd /tmp; asset=dpyproxy-1.0.0-source.tar.gz; \
    curl -fsSL "https://github.com/NullRoute-Lab/tor-docker-compose/releases/download/compose-assets-v1/$asset" -o "$asset"; \
    sha256sum -c assets.sha256; \
    tar -xzf "$asset" --strip-components=1 -C /app; rm "$asset"

# Download dependencies as a separate step to take advantage of Docker's caching.
RUN pip install -r requirements.txt

# Run the web service on container startup.
# Change parameters in docker-compose.yml
ENTRYPOINT ["python3", "main.py"]