FROM ghcr.io/astral-sh/uv:latest AS uv
FROM denoland/deno:bin-2.5.6 AS deno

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
COPY --from=deno /deno /usr/local/bin/deno

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
ARG YT_DLP_VERSION=""
ARG INSTALL_EMBEDDINGS=true
LABEL io.mcptube.yt-dlp.version="${YT_DLP_VERSION}"
RUN EXTRAS="."; \
    if [ "$INSTALL_EMBEDDINGS" = "true" ]; then EXTRAS=".[embeddings]"; fi; \
    if [ -n "$YT_DLP_VERSION" ]; then \
        uv pip install --system --no-cache "yt-dlp==${YT_DLP_VERSION}" "$EXTRAS"; \
    else \
        uv pip install --system --no-cache "$EXTRAS"; \
    fi

ENV HOME=/home/mcptube \
    MCPTUBE_DATA_DIR=/home/mcptube/.mcptube \
    FASTMCP_HOME=/home/mcptube/.mcptube/fastmcp \
    MCPTUBE_YTDLP_COOKIES=/home/mcptube/.mcptube/cookies.txt

USER mcptube

EXPOSE 9093

ENTRYPOINT ["mcptube", "serve", "--host", "0.0.0.0", "--port", "9093"]
