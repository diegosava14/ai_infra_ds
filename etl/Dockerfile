FROM python:3.12-slim

# uv binary from the official image (version pinned for reproducible builds)
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Install dependencies exactly as pinned in uv.lock (--frozen: fail if the lock is out of date)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
ENV PATH="/app/.venv/bin:$PATH"

COPY src/ ./src/

# Run as a non-root user; /data is where the bronze files are written (mounted as a volume)
RUN useradd --create-home --uid 1000 etl \
    && mkdir -p /data \
    && chown etl:etl /data
USER etl

WORKDIR /app/src
ENTRYPOINT ["python", "etl.py"]
CMD ["--stages", "bronze,silver,gold"]
