import type { LedgerEntry, VerifyReport } from "../types.ts";

interface LedgerPanelProps {
  entries: LedgerEntry[];
  verify: VerifyReport | null;
}

export function LedgerPanel({ entries, verify }: LedgerPanelProps) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Ledger feed</h2>
        <span
          className={`chip ${verify ? (verify.ok ? "ok" : "bad") : "warn"}`}
          title={verify?.violations.join("\n") ?? ""}
        >
          {verify ? (verify.ok ? `integrity OK · ${verify.checked_entries} entries` : "VIOLATIONS") : "verifying…"}
        </span>
      </div>
      <table className="ledger">
        <thead>
          <tr>
            <th>#</th>
            <th>type</th>
            <th className="right">amount</th>
            <th>flow</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => (
            <tr key={entry.seq} className={`entry-${entry.entry_type}`}>
              <td>{entry.seq}</td>
              <td>
                <span className={`kind ${entry.entry_type}`}>{entry.entry_type}</span>
              </td>
              <td className="right">
                {entry.amount} {entry.currency}
              </td>
              <td className="flow" title={entry.memo}>
                {entry.debit} → {entry.credit}
              </td>
            </tr>
          ))}
          {entries.length === 0 && (
            <tr>
              <td colSpan={4} className="empty">
                Ledger is empty — the first trade will mint and hold funds here.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </section>
  );
}
