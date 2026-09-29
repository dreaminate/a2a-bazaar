# a2a-bazaar market service image.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

# Install dependencies first for layer caching; uv.lock guarantees reproducibility.
# UV_EXTRAS selects optional dependency groups, e.g. --build-arg UV_EXTRAS=postgres
ARG UV_EXTRAS=""
COPY pyproject.toml uv.lock ./
RUN if [ -n "$UV_EXTRAS" ]; then uv sync --frozen --no-dev --extra "$UV_EXTRAS"; \
    else uv sync --frozen --no-dev; fi

COPY src ./src

EXPOSE 8000
CMD ["uv", "run", "--no-dev", "uvicorn", "market.main:app", "--host", "0.0.0.0", "--port", "8000"]
