FROM ghcr.io/astral-sh/uv:latest AS uv

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

RUN apt-get update -qq && \
    apt-get install -y -qq ffmpeg && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd -g 1000 mcptube && \
    useradd -m -u 1000 -g mcptube -s /bin/bash mcptube && \
    install -d -o mcptube -g mcptube /home/mcptube/.mcptube

COPY --from=uv /uv /uvx /bin/

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN uv pip install --system --no-cache .

ENV HOME=/home/mcptube \
    MCPTUBE_DATA_DIR=/home/mcptube/.mcptube

USER mcptube

EXPOSE 9093

ENTRYPOINT ["mcptube", "serve", "--host", "0.0.0.0", "--port", "9093"]
