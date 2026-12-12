FROM python:3.12-slim

# uv binary from the official image (same pinned version as the ETL image)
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

# database/ (ml.sql) and output/ (charts) are mounted by docker-compose.yml
ENV DATABASE_DIR=/app/database \
    MODEL_OUTPUT_DIR=/app/output

# Run as a non-root user
RUN useradd --create-home --uid 1000 model \
    && mkdir -p /app/output \
    && chown model:model /app/output
USER model

WORKDIR /app/src
ENTRYPOINT ["python", "price.py"]
