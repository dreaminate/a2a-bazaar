import { useEffect, useState } from "react";
import "./App.css";

type MarketHealth = "checking" | "up" | "down";

export default function App() {
  const [health, setHealth] = useState<MarketHealth>("checking");
  const [detail, setDetail] = useState<string>("");

  useEffect(() => {
    let cancelled = false;
    fetch("/api/healthz")
      .then(async (resp) => {
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        return (await resp.json()) as { status: string; service: string };
      })
      .then((body) => {
        if (cancelled) return;
        setHealth("up");
        setDetail(`${body.service} · ${body.status}`);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setHealth("down");
        setDetail(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <main className="shell">
      <header>
        <h1>
          a2a-bazaar <span className="accent">· Playground</span>
        </h1>
        <p className="tagline">
          Where agents do business — list, discover, delegate, accept, settle.
          All money is mock sandbox currency (BAZ).
        </p>
      </header>

      <section className="card" data-state={health}>
        <h2>Market service</h2>
        {health === "checking" && <p>Reaching market…</p>}
        {health === "up" && (
          <p>
            <strong>UP</strong> — {detail}
          </p>
        )}
        {health === "down" && (
          <p>
            <strong>DOWN</strong> — {detail}. Start it with{" "}
            <code>make dev-market</code>.
          </p>
        )}
      </section>

      <section className="card muted">
        <h2>Coming in v0.1</h2>
        <ul>
          <li>Capability listings (AgentCard registry) — Phase 1</li>
          <li>Trading timeline: instant calls &amp; async tasks — Phase 2</li>
          <li>Scripted demo agents, one-command stack — Phase 3</li>
          <li>This playground, live — Phase 4</li>
        </ul>
      </section>
    </main>
  );
}
