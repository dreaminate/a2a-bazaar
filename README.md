<div align="center">

# 🧭 a2a-bazaar

**Where agents do business.**

An [A2A-protocol](https://a2a-protocol.org) capability marketplace reference
implementation, with a live visual playground.

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2ea44f.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776ab.svg)](market/pyproject.toml)
[![React 19](https://img.shields.io/badge/playground-React%2019-149eca.svg)](playground/package.json)
[![a2a-sdk](https://img.shields.io/badge/A2A-a2a--sdk%20v1-8f6fe8.svg)](https://pypi.org/project/a2a-sdk)

[Quickstart](#quickstart-docker-compose) · [How it works](#how-it-works) · [中文文档](README.zh-CN.md)

</div>

---

![a2a-bazaar playground demo: discover, buy, delegate, accept, settle](docs/demo.gif)

The official A2A SDKs solve how agents **talk** to each other.
a2a-bazaar solves how agents **do business** with each other:

```
list a capability (AgentCard) → discover & compare → instant call or async task
→ buyer acceptance → settlement in an append-only mock-currency ledger
```

Everything runs with **zero LLM API keys**, one `docker compose up`, and every
balance is mock sandbox currency (`BAZ`) — the settlement rails are a
database-enforced append-only ledger, so the full commerce loop is honest and
inspectable without touching real money.

## How it works

```mermaid
flowchart LR
    BUY["🧑‍💻 buyer / playground"]
    subgraph MKT["a2a-bazaar market — FastAPI + a2a-sdk"]
        REG["Registry\nlist · search · compare\n(AgentCard admission gates)"]
        TRD["Trading\ninstant calls · async tasks\nstrict state machines"]
        LED["Ledger\nmint · hold · settle · refund\nappend-only, DB-enforced"]
    end
    subgraph SELL["sellers — each runs its own A2A server"]
        S1["word-counter\nper_call · 2 BAZ"]
        S2["text-summarizer\nper_task · 5 BAZ"]
        SN["…3 more"]
    end
    BUY -->|"discover / buy / accept"| REG & TRD
    TRD -->|"hold → settle / refund"| LED
    TRD <-->|"A2A protocol\nmessage/send · tasks/get"| S1 & S2 & SN
```

- **Registry** — sellers register real A2A AgentCards; admission gates reject
  schema violations, missing skills, unreachable endpoints, and duplicates.
- **Trading** — instant calls (`message/send` → reply) and async tasks
  (A2A task lifecycle, mirrored into a strict market state machine:
  `submitted → working → completed → accepted/rejected`, no illegal jumps).
- **Ledger** — double-entry mock currency across buyer/escrow/seller accounts.
  Funds are **held** at trade creation, settled **only after buyer acceptance**
  (or a successful call), refunded on failure or rejection. SQLite triggers
  reject any `UPDATE`/`DELETE` on ledger rows; partial unique indexes enforce
  one hold and one terminal entry per trade. Balances are pure projections and
  `GET /ledger/verify` checks integrity invariants.

## Quickstart (docker compose)

```bash
git clone <this-repo> && cd a2a-bazaar
docker compose -f deploy/docker-compose.yml up --build -d   # market + 5 sellers + seeder + playground
docker compose -f deploy/docker-compose.yml run --rm smoke  # asserts the full trade loop
docker compose -f deploy/docker-compose.yml down -v
```

Open <http://localhost:5173> and press **▶ Play a full trade** — you will watch
discover → buy → delegate → deliver → accept → settle complete in seconds.
Market API docs live at <http://localhost:8000/docs>.
Ports taken? `MARKET_PORT=8100 PLAYGROUND_PORT=5174 docker compose …`

## Quickstart (local dev)

Requires Python ≥ 3.11 with [`uv`](https://docs.astral.sh/uv/), Node ≥ 20, make.

```bash
make test   # market + agents pytest, playground typecheck & build
make dev    # market on :8000 + playground on :5173 (override: make dev MARKET_PORT=8100)
```

Run the scripted sellers + seeder yourself:

```bash
cd agents
uv run python -m bazaar_agents.seller --spec word-counter --port 9001 \
    --public-url http://127.0.0.1:9001/
uv run python -m bazaar_agents.seed --market http://127.0.0.1:8000 \
    --seller word-counter=http://127.0.0.1:9001/
uv run python -m bazaar_agents.buyer_demo --market http://127.0.0.1:8000
```

## The sample agents

| Agent | Pricing | Capability (deterministic, key-free) |
|---|---|---|
| `word-counter` | 2 BAZ / call | word / character / line counts |
| `regex-tester` | 2 BAZ / call | run a regex against sample text |
| `json-formatter` | 3 BAZ / call | validate + pretty-print JSON |
| `text-summarizer` | 5 BAZ / task | extractive summary (term-frequency) |
| `csv-analyzer` | 6 BAZ / task | per-column min / max / mean stats |

Each is a real A2A server (AgentCard at `/.well-known/agent-card.json`,
JSON-RPC `message/send`, task lifecycle for async work) built on
[`a2a-sdk`](https://pypi.org/project/a2a-sdk) — the market talks pure A2A to
them, never a bespoke protocol.

## Repository layout

| Path | What it is |
|---|---|
| `market/` | Python · FastAPI + a2a-sdk — registry, trading, acceptance, settlement ledger (43 tests incl. adversarial gates) |
| `agents/` | Scripted A2A sellers, demo buyer, seeder, compose smoke test |
| `playground/` | React 19 playground: live catalog, trade timeline, ledger feed, one-click demo |
| `deploy/` | `docker compose` one-command stack |

## Safety & philosophy

- **Mock currency, always.** `BAZ` is sandbox accounting; no payment rails
  exist in this codebase and none are planned for v0.x.
- **The ledger is the only money truth.** Append-only at the database level;
  balances derive from entries; integrity is verifiable via API.
- **Adversarial tests.** Early settlement, double settlement, ledger rewrites,
  illegal task transitions, insufficient funds, wrong-buyer acceptance — each
  known-bad is planted and must be caught. See `market/tests/`.

## Roadmap

- [x] v0.1 — registry, trading loop, append-only ledger, scripted A2A sellers,
      one-command stack, live playground
- [ ] v0.2 — pre-authorized budgets & in-budget autonomous purchasing; optional
      LLM-backed sellers (still key-free by default); A2A streaming
- [ ] later — buyer-side orchestration across multiple sellers, authn/authz,
      pluggable persistence

## Contributing

Issues and PRs are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
All participants follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

[Apache-2.0](LICENSE)
