import { useState } from "react";
import type { Trade, TradeStatus } from "../types.ts";

interface TradesPanelProps {
  trades: Trade[];
  onPoll: (trade: Trade) => void;
  onAccept: (trade: Trade) => void;
  onCancel: (trade: Trade) => void;
  onAnswer: (trade: Trade, text: string) => void;
  busy: boolean;
}

const STATUS_LABEL: Record<TradeStatus, { label: string; tone: string }> = {
  pending: { label: "pending", tone: "warn" },
  submitted: { label: "submitted · funds held", tone: "warn" },
  working: { label: "working", tone: "info" },
  input_required: { label: "seller needs input · funds held", tone: "warn" },
  completed: { label: "delivered · awaiting acceptance", tone: "info" },
  succeeded: { label: "succeeded · settled", tone: "ok" },
  accepted: { label: "accepted · settled", tone: "ok" },
  failed: { label: "failed · refunded", tone: "bad" },
  rejected: { label: "rejected · refunded", tone: "bad" },
  canceled: { label: "canceled · refunded", tone: "bad" },
};

function resultPreview(trade: Trade): string {
  if (trade.error) return trade.error;
  if (trade.result === null || trade.result === undefined) return "";
  const text = JSON.stringify(trade.result);
  return text.length > 90 ? `${text.slice(0, 90)}…` : text;
}

function AnswerBox({
  trade,
  onAnswer,
  busy,
}: {
  trade: Trade;
  onAnswer: (trade: Trade, text: string) => void;
  busy: boolean;
}) {
  const [text, setText] = useState("");
  const send = () => {
    if (!text.trim() || busy) return;
    onAnswer(trade, text.trim());
    setText("");
  };
  return (
    <div className="trade-actions answer">
      <input
        value={text}
        disabled={busy}
        placeholder="answer the seller…"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") send();
        }}
      />
      <button className="primary" disabled={busy || !text.trim()} onClick={send}>
        Send answer
      </button>
    </div>
  );
}

export function TradesPanel({
  trades,
  onPoll,
  onAccept,
  onCancel,
  onAnswer,
  busy,
}: TradesPanelProps) {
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
              {(trade.status === "canceled" || trade.status === "rejected") &&
                trade.reject_reason && (
                  <div className="trade-meta">reason · {trade.reject_reason}</div>
                )}
              {trade.kind === "task" &&
                (trade.status === "submitted" ||
                  trade.status === "working" ||
                  trade.status === "input_required") && (
                <div className="trade-actions">
                  <button disabled={busy} onClick={() => onPoll(trade)} title="Push usually delivers; polling is the manual fallback">
                    Poll seller
                  </button>
                  <button
                    className="danger"
                    disabled={busy}
                    onClick={() => onCancel(trade)}
                    title="Refund the escrow and tell the seller to stop (best-effort)"
                  >
                    Cancel &amp; refund
                  </button>
                </div>
              )}
              {trade.kind === "task" && trade.status === "input_required" && (
                <AnswerBox trade={trade} onAnswer={onAnswer} busy={busy} />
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
