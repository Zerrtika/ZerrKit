# ZerrKit - Power User Toolkit container image.
# Runtime dependencies are listed in requirements.txt (Sanic, loguru and the
# optional Redis/Valkey and database clients).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# The Docker Toolkit talks to the host daemon through a mounted
# /var/run/docker.sock, so the image needs a CLI that can speak to it. The
# Debian docker-cli and docker-compose packages provide the CLI and the
# Compose plugin used by both Docker plugins, without bundling a daemon.
# openssh-client is required by the SSH Toolkit's browser terminal; without it
# the plugin starts but every connection reports that ssh is missing from PATH.
RUN apt-get update \
    && apt-get install -y --no-install-recommends docker-cli docker-compose openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p plugins runtime/logs logs

# The app binds to 127.0.0.1 by default on a host. Inside a container it must
# listen on all interfaces for Docker port publishing to work; publish the
# container port to 127.0.0.1 on the host (see docker-compose.example.yml).
# Authentication is on by default with a first-run setup; keep the published
# port on a trusted network.
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=3).read()" || exit 1

# The container is a CLI web server only: no console TUI and no desktop GUI.
# The entry point always runs the Sanic server, bound to 0.0.0.0 by default,
# and forwards extra `docker run` arguments as CLI flags (--port, --verbose).
# TUI/GUI flags are rejected with a clear error.
ENTRYPOINT ["python", "docker_entrypoint.py"]
