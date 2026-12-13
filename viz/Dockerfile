FROM python:3.12-slim

# uv binary from the official image (same pinned version as the etl image)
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
# Our tab icon, installed in Streamlit's own static files so every browser finds it
# (Safari doesn't show the one page_icon sets; see the script for why)
COPY scripts/ ./scripts/
RUN python scripts/install_icon.py src/favicon.png
# Theme and server settings. Streamlit reads .streamlit/ from the folder it runs in,
# so it runs from /app (the same as `cd viz && uv run streamlit run src/app.py` locally).
COPY .streamlit/ ./.streamlit/

# Run as a non-root user
RUN useradd --create-home --uid 1000 viz
USER viz

EXPOSE 8501

# Long-running service (unlike etl, which runs once and exits).
# 0.0.0.0 so the port published by Compose reaches it (headless etc. are in .streamlit/config.toml).
ENTRYPOINT ["streamlit", "run", "src/app.py", "--server.address=0.0.0.0", "--server.port=8501"]
