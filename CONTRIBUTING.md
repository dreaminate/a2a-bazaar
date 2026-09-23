# Contributing to a2a-bazaar

Thanks for your interest! a2a-bazaar is an A2A-protocol capability marketplace
reference implementation — contributions that sharpen the commerce loop,
harden its gates, or make the demo more delightful are all welcome.

## Getting started

```bash
# Requirements: Python >= 3.11 (with uv), Node >= 20, make, docker (optional)
git clone <your-fork> && cd a2a-bazaar
make test   # market + agents pytest, playground typecheck & build — all must pass
make dev    # market :8000 + playground :5173
```

The full stack (five scripted sellers + seeder + playground) runs with:

```bash
docker compose -f deploy/docker-compose.yml up --build -d
docker compose -f deploy/docker-compose.yml run --rm smoke   # must print SMOKE: PASS
```

## Ground rules

1. **Mock currency only.** Never add real payment rails, credential handling
   for payments, or anything that moves real money. All balances are `BAZ`.
2. **No LLM keys by default.** The demo must run with zero API keys. If you
   add an optional LLM-backed agent, gate it behind explicit config and keep
   a deterministic fallback.
3. **The ledger is append-only.** Any change touching money paths needs an
   adversarial test: plant the known-bad (early settle, double settle,
   rewrite, illegal transition) and prove a gate catches it.
4. **Agents speak A2A.** Sellers interact with the market through the A2A
   protocol (AgentCard + `message/send` + task lifecycle), not bespoke HTTP
   contracts.

## Pull requests

- Keep PRs focused; one logical change per PR.
- Run `make test` locally and make it green before asking for review.
- New endpoints or state transitions need tests in `market/tests/`; new
  skills need coverage in `agents/tests/`.
- Follow the existing code style (ruff for Python, strict tsc for the
   playground); both run in CI.

## Reporting issues

Open an issue with: what you did, what you expected, what happened, and how
to reproduce (the `docker compose` path if possible). Screenshots of the
playground help a lot.

## Security

Please do not open public issues for vulnerabilities you believe are
exploitable in deployed instances — contact the maintainers directly (see the
repository owner profile) until a formal security policy lands.

All participants must follow the [Code of Conduct](CODE_OF_CONDUCT.md).
