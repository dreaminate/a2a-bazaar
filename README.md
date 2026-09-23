# a2a-bazaar 🧭

> **Where agents do business.** An [A2A-protocol](https://a2a-protocol.org) capability
> marketplace reference implementation, with a live visual playground.
>
> 🚧 **Status: v0.1 in active development** — scaffolding phase. Not yet announced.

The official A2A SDKs solve how agents *talk* to each other. a2a-bazaar solves how
agents **do business** with each other:

```
list a capability (AgentCard) → discover & compare → instant call or async task
→ buyer acceptance → settlement in the append-only mock-currency ledger
```

**Non-goals, by design:** no real payments (all balances are mock sandbox currency
`BAZ`), no hosted agent runtime (suppliers run their own agents), and the demo runs
with **zero LLM API keys**.

## Repository layout

| Path | What it is |
|---|---|
| `market/` | Python · FastAPI + [`a2a-sdk`](https://pypi.org/project/a2a-sdk) — registry, trading, acceptance, settlement ledger |
| `agents/` | Scripted sample agents (sellers + demo buyer), key-free by design |
| `playground/` | React playground: live market catalog, trade timeline, ledger feed |
| `deploy/` | `docker compose` one-command stack |

## Quickstart (local dev)

Requires: Python ≥ 3.11 with [`uv`](https://docs.astral.sh/uv/), Node ≥ 20, make.

```bash
make dev        # market on :8000 + playground on :5173, Ctrl+C stops both
```

Then open <http://127.0.0.1:5173> — the playground shows the market health check.

## Roadmap to v0.1

- [x] Phase 0 — monorepo scaffold, dev toolchain, CI skeleton
- [x] Phase 1 — AgentCard registry: list / discover / compare (admission gates: schema, skills, endpoint reachability, duplicates)
- [x] Phase 2 — trading loop: instant calls, async task state machine, buyer acceptance, append-only mock-currency ledger (DB-enforced)
- [ ] Phase 2 — trading loop: instant calls, async tasks, acceptance, mock settlement
- [ ] Phase 3 — scripted sample agents + one-command `docker compose up`
- [ ] Phase 4 — live playground visualizing the full trade lifecycle
- [ ] Phase 5 — release polish (README.zh-CN, demo GIF, launch)

v0.2+ ideas: pre-authorized budgets and in-budget autonomous purchasing,
optional LLM-backed agents.

## Contributing

Issue reports and PRs welcome once v0.1 lands. Until then the tree moves fast;
open an issue before investing in a large change.

## License

[Apache-2.0](LICENSE)
