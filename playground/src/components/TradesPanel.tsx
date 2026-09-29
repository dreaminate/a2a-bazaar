import type { Trade, TradeStatus } from "../types.ts";

interface TradesPanelProps {
  trades: Trade[];
  onPoll: (trade: Trade) => void;
  onAccept: (trade: Trade) => void;
  busy: boolean;
}

const STATUS_LABEL: Record<TradeStatus, { label: string; tone: string }> = {
  pending: { label: "pending", tone: "warn" },
  submitted: { label: "submitted · funds held", tone: "warn" },
  working: { label: "working", tone: "info" },
  completed: { label: "delivered · awaiting acceptance", tone: "info" },
  succeeded: { label: "succeeded · settled", tone: "ok" },
  accepted: { label: "accepted · settled", tone: "ok" },
  failed: { label: "failed · refunded", tone: "bad" },
  rejected: { label: "rejected · refunded", tone: "bad" },
};

function resultPreview(trade: Trade): string {
  if (trade.error) return trade.error;
  if (trade.result === null || trade.result === undefined) return "";
  const text = JSON.stringify(trade.result);
  return text.length > 90 ? `${text.slice(0, 90)}…` : text;
}

export function TradesPanel({ trades, onPoll, onAccept, busy }: TradesPanelProps) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Trade timeline</h2>
        <span className="count">{trades.length} trades</span>
      </div>
      <ul className="trades">
        {trades.length === 0 && <li className="empty">No trades yet — press “Play a full trade”.</li>}
        {trades.map((trade) => {
          const status = STATUS_LABEL[trade.status];
          return (
            <li key={trade.id} className="trade">
              <div className="trade-top">
                <span className={`kind ${trade.kind}`}>{trade.kind}</span>
                {trade.budget_id && (
                  <span className="chip info" title={`budget ${trade.budget_id}`}>
                    🤖 in-budget
                  </span>
                )}
                <span className={`chip ${status.tone}`}>{status.label}</span>
                <span className="price">
                  {trade.price_amount} {trade.currency}
                </span>
              </div>
              <div className="trade-meta">
                {trade.id.slice(0, 8)} · {trade.buyer_ref} · listing {trade.listing_id.slice(0, 8)}
              </div>
              {trade.a2a_events?.length > 0 && (
                <div className="trade-meta stream">
                  a2a stream · {trade.a2a_events.join(" → ")}
                </div>
              )}
              {resultPreview(trade) && (
                <pre className="result">{resultPreview(trade)}</pre>
              )}
              {trade.kind === "task" && (trade.status === "submitted" || trade.status === "working") && (
                <button disabled={busy} onClick={() => onPoll(trade)} title="Push usually delivers; polling is the manual fallback">
                  Poll seller
                </button>
              )}
              {trade.kind === "task" && trade.status === "completed" && (
                <div className="trade-actions">
                  <button className="primary" disabled={busy} onClick={() => onAccept(trade)}>
                    Accept &amp; settle
                  </button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
