FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
COPY config ./config
COPY examples ./examples
COPY scripts ./scripts
RUN uv sync --frozen --no-dev && useradd --create-home factory \
    && mkdir /app/data && chown -R factory:factory /app
USER factory
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8765
CMD ["factory", "serve", "--host", "0.0.0.0"]
