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
→ buyer acceptance (or pre-authorized auto-accept) → settlement in an
append-only mock-currency ledger — and chain multiple sellers into pipelines
inside one pre-authorized budget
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
    TRD <-->|"A2A protocol\nmessage/stream · tasks/get"| S1 & S2 & SN
```

- **Registry** — sellers register real A2A AgentCards; admission gates reject
  schema violations, missing skills, unreachable endpoints, and duplicates.
- **Trading** — instant calls and async tasks over A2A `message/stream` (SSE),
  mirrored into a strict market state machine:
  `submitted → working → completed → accepted/rejected`, no illegal jumps.
  Each trade records the seller's actual stream trace
  (`task:working → artifact → status:completed`).
- **Budgets** — pre-authorized spend caps with one-time grant tokens;
  autonomous purchases stay inside per-trade and total limits, and auto-accept
  settles through the same gates as a human buyer.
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
| `llm-writer` *(optional)* | 8 BAZ / task | LLM micro-story writer; falls back to a deterministic composer with no API key |

Each is a real A2A server (AgentCard at `/.well-known/agent-card.json`,
JSON-RPC, task lifecycle, `message/stream` SSE) built on
[`a2a-sdk`](https://pypi.org/project/a2a-sdk) — the market talks pure A2A to
them, never a bespoke protocol.

## Autonomous purchasing (v0.2)

A buyer pre-authorizes a **budget** — at most N BAZ per trade, M BAZ in total,
optionally scoped to one listing — and receives a one-time **grant token** to
hand to their buying agent:

```bash
curl -s -X POST localhost:8000/budgets -H 'Content-Type: application/json' -d '{
  "buyer_ref": "auto-buyer", "per_trade_limit": 5, "total_limit": 10, "auto_accept": true
}'
# -> { "id": "…", "grant_token": "…", … }

curl -s -X POST localhost:8000/budgets/<id>/buy -H 'Content-Type: application/json' -d '{
  "grant_token": "…", "listing_id": "…", "input": "…"
}'
```

Every purchase passes the budget gates before any funds move: token check,
listing scope, per-trade cap, and total capacity (refunded trades give
capacity back). With `auto_accept: true`, completed task deliverables are
accepted and settled through the *same* state machine and ledger gates as a
human acceptance — watch it with the playground's **🤖 Agent autopilot**
button, or run `uv run python -m bazaar_agents.buyer_auto --market http://127.0.0.1:8000`.

To try the LLM-backed seller (no key needed — it falls back deterministically):

```bash
BAZAAR_LLM_API_KEY=sk-… docker compose -f deploy/docker-compose.yml --profile llm up --build -d
```

## Multi-seller pipelines (v0.3)

The orchestrator is a *buyer-side* agent: the market gains no new powers, every
step is a normal trade purchased under a pre-authorized budget. A plan says
which capability each step needs (by `listing_id`, `skill`, or cheapest `query`
match) and what to feed it — a literal, or an earlier step's output referenced
as `$0.summary` (references work inside nested JSON too):

```json
{
  "buyer_ref": "orchestrator",
  "budget": {"per_trade_limit": 5, "total_limit": 10, "auto_accept": true},
  "steps": [
    {"use": {"skill": "summarize"}, "input": "a long text ..."},
    {"use": {"query": "word"},      "input": "$0.summary"}
  ]
}
```

```bash
uv run python -m bazaar_agents.orchestrator --market http://127.0.0.1:8000 --demo
# budget authorized: 10 BAZ total ... for 3 steps
# step 0: text-summarizer delivered for 5 BAZ -> accepted
# step 1: word-counter delivered for 2 BAZ -> succeeded
# step 2: json-formatter delivered for 3 BAZ -> succeeded
# pipeline: COMPLETE
```

The run stops at the first failure (unmatched step, over-budget price, failed
delivery) — already-spent steps stay settled, refunds flow automatically. The
playground's **⛓ Orchestrate sellers** button plays a narrated two-seller chain.

## Repository layout

| Path | What it is |
|---|---|
| `market/` | Python · FastAPI + a2a-sdk — registry, trading, acceptance, settlement ledger (56 tests incl. adversarial gates) |
| `agents/` | Scripted A2A sellers, demo/autonomous/orchestrating buyers, seeder, compose smoke test |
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
- [x] v0.2 — pre-authorized budgets & in-budget autonomous purchasing; optional
      LLM-backed sellers (still key-free by default); A2A streaming
- [x] v0.3 — buyer-side orchestration across multiple sellers (plan → chain
      outputs → one budget, stop at first failure)
- [ ] later — authn/authz, pluggable persistence

## Contributing

Issues and PRs are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
All participants follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

[Apache-2.0](LICENSE)
