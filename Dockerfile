# ZerrKit - Power User Toolkit container image.
# Runtime dependencies are Sanic and loguru (see requirements.txt).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p runtime/logs logs

# The app binds to 127.0.0.1 by default on a host. Inside a container it must
# listen on all interfaces for Docker port publishing to work; publish the
# container port to 127.0.0.1 on the host (see docker-compose.example.yml).
# There is NO authentication — never expose the published port publicly.
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=3).read()" || exit 1

CMD ["python", "control_panel/app.py", "--host", "0.0.0.0", "--port", "8765"]
