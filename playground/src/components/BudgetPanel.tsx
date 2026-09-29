import { useState } from "react";
import type { Budget, Listing } from "../types.ts";

interface BudgetPanelProps {
  budgets: Budget[];
  listings: Listing[];
  /** grant tokens captured at creation; needed for agent purchases */
  tokens: Record<string, string>;
  busy: boolean;
  onCreate: (form: {
    listingId: string | null;
    perTrade: number;
    total: number;
    autoAccept: boolean;
  }) => Promise<Budget | null>;
  onBuy: (budget: Budget, token: string, listingId: string | null) => void;
  onRevoke: (budget: Budget) => void;
  onAutopilot: () => void;
  playing: boolean;
}

export function BudgetPanel({
  budgets,
  listings,
  tokens,
  busy,
  onCreate,
  onBuy,
  onRevoke,
  onAutopilot,
  playing,
}: BudgetPanelProps) {
  const [scope, setScope] = useState<string>("");
  const [perTrade, setPerTrade] = useState(6);
  const [total, setTotal] = useState(15);
  const [autoAccept, setAutoAccept] = useState(true);
  const [picks, setPicks] = useState<Record<string, string>>({});

  const nameFor = (id: string | null): string =>
    id ? (listings.find((l) => l.id === id)?.agent_name ?? id.slice(0, 8)) : "any listing";

  const submit = async () => {
    const created = await onCreate({
      listingId: scope || null,
      perTrade: perTrade,
      total: total,
      autoAccept: autoAccept,
    });
    if (created) setScope("");
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Pre-authorized budgets</h2>
        <button
          className="primary auto"
          disabled={busy || playing}
          onClick={onAutopilot}
          title="Authorize a budget, then let an agent buy inside it unattended"
        >
          🤖 Agent autopilot
        </button>
      </div>

      <div className="controls budget-form">
        <span className="inline">
          scope
          <select value={scope} onChange={(e) => setScope(e.target.value)}>
            <option value="">any listing</option>
            {listings.map((l) => (
              <option key={l.id} value={l.id}>
                {l.agent_name} ({l.pricing.amount} BAZ)
              </option>
            ))}
          </select>
        </span>
        <span className="inline">
          per trade
          <input
            type="number"
            min={1}
            value={perTrade}
            onChange={(e) => setPerTrade(Number(e.target.value) || 1)}
            style={{ width: 64 }}
          />
        </span>
        <span className="inline">
          total
          <input
            type="number"
            min={1}
            value={total}
            onChange={(e) => setTotal(Number(e.target.value) || 1)}
            style={{ width: 64 }}
          />
        </span>
        <label className="inline">
          <input
            type="checkbox"
            checked={autoAccept}
            onChange={(e) => setAutoAccept(e.target.checked)}
          />
          auto-accept
        </label>
        <button disabled={busy} onClick={submit}>
          Authorize
        </button>
      </div>

      <ul className="budgets">
        {budgets.length === 0 && (
          <li className="empty">
            No budgets yet — authorize one, hand the grant token to your agent,
            and watch it shop inside the limit.
          </li>
        )}
        {budgets.map((b) => {
          const token = tokens[b.id];
          const pick = picks[b.id] ?? "";
          const canBuy = b.status === "active" && !!token && (b.listing_id || pick);
          return (
            <li key={b.id} className="budget" data-status={b.status}>
              <div className="budget-top">
                <strong>{b.buyer_ref}</strong>
                <span className={`chip ${b.status === "active" ? "ok" : "bad"}`}>
                  {b.status}
                </span>
                {b.auto_accept && <span className="chip info">auto-accept</span>}
                <span className="count">{nameFor(b.listing_id)}</span>
              </div>
              <div className="meter" title={`${b.spent_baz} of ${b.total_limit} BAZ committed`}>
                <div
                  className="meter-fill"
                  style={{
                    width: `${Math.min(100, (b.spent_baz / b.total_limit) * 100)}%`,
                  }}
                />
              </div>
              <div className="budget-meta">
                {b.spent_baz}/{b.total_limit} BAZ committed · {b.remaining_baz} left ·
                max {b.per_trade_limit}/trade
              </div>
              {!token && b.status === "active" && (
                <div className="budget-meta warn">
                  no grant token in this session — purchases need the token from
                  creation
                </div>
              )}
              <div className="budget-actions">
                {!b.listing_id && b.status === "active" && (
                  <select
                    value={pick}
                    onChange={(e) => setPicks((p) => ({ ...p, [b.id]: e.target.value }))}
                  >
                    <option value="">pick listing…</option>
                    {listings.map((l) => (
                      <option key={l.id} value={l.id}>
                        {l.agent_name} ({l.pricing.amount} BAZ)
                      </option>
                    ))}
                  </select>
                )}
                <button disabled={busy || !canBuy} onClick={() => onBuy(b, token, b.listing_id ?? pick)}>
                  🤖 buy within budget
                </button>
                {b.status === "active" && (
                  <button disabled={busy} onClick={() => onRevoke(b)}>
                    Revoke
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
