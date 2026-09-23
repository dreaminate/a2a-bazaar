# a2a-bazaar seller/seed/smoke agents image.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY src ./src

# Sellers, the seeder and the smoke test all run from this image;
# the compose file sets the command per service.
CMD ["uv", "run", "python", "-m", "bazaar_agents.seller", "--help"]
