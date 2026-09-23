# a2a-bazaar market service image.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

# Install dependencies first for layer caching; uv.lock guarantees reproducibility.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY src ./src

EXPOSE 8000
CMD ["uv", "run", "--no-dev", "uvicorn", "market.main:app", "--host", "0.0.0.0", "--port", "8000"]
