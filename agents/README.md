# Sample agents (Phase 3)

This directory will hold the scripted sample agents for the a2a-bazaar demo:

- **3–5 seller agents** — each an independent A2A server exposing one capability
  via an AgentCard, with deterministic (non-LLM) output and a posted price.
  Candidates under evaluation: translator, summarizer, regex-tester,
  csv-analyzer, code-formatter.
- **1 buyer agent** — walks the full loop for the playground demo: discover →
  compare → delegate → accept → trigger settlement.

Constraints (already decided, see the plan):

- No LLM API key may be required anywhere in the demo.
- All pricing/settlement is mock sandbox currency (`BAZ`); no real payments.
- Sellers run as their own processes (the market never hosts agent code).
