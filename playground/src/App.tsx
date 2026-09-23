import { useCallback, useEffect, useRef, useState } from "react";
import { api, type SortOrder } from "./api.ts";
import type { Listing, Trade, VerifyReport, LedgerEntry } from "./types.ts";
import type { NarrativeStep } from "./components/NarrativePanel.tsx";
import { Catalog } from "./components/Catalog.tsx";
import { TradesPanel } from "./components/TradesPanel.tsx";
import { LedgerPanel } from "./components/LedgerPanel.tsx";
import { NarrativePanel } from "./components/NarrativePanel.tsx";
import "./App.css";

const BUYER = "demo-buyer";
const CALL_INPUT = "The a2a bazaar lets agents do business with each other.";
const TASK_INPUT =
  "Agents list their capabilities on the market. Buyers discover them and compare " +
  "prices. A trade freezes the funds in escrow. The seller delivers the work. " +
  "The buyer accepts, and the ledger settles the payment.";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export default function App() {
  const [listings, setListings] = useState<Listing[]>([]);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [verify, setVerify] = useState<VerifyReport | null>(null);
  const [balance, setBalance] = useState<number | null>(null);
  const [marketUp, setMarketUp] = useState(true);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<SortOrder>("price_asc");
  const [onlineOnly, setOnlineOnly] = useState(false);
  const [steps, setSteps] = useState<NarrativeStep[]>([]);
  const [playing, setPlaying] = useState(false);
  const [busy, setBusy] = useState(false);
  const playingRef = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const [ls, ts, lg, vf, acc] = await Promise.all([
        api.listings({ query, sort }),
        api.trades(),
        api.ledger(),
        api.verify(),
        api.account(BUYER),
      ]);
      setListings(ls);
      setTrades(ts);
      setLedger(lg);
      setVerify(vf);
      setBalance(acc.balance);
      setMarketUp(true);
    } catch {
      setMarketUp(false);
    }
  }, [query, sort]);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 2500);
    return () => clearInterval(timer);
  }, [refresh]);

  const say = useCallback((text: string, tone: NarrativeStep["tone"] = "info") => {
    const at = new Date().toLocaleTimeString();
    setSteps((prev) => [...prev, { at, text, tone }]);
  }, []);

  const playDemo = useCallback(async () => {
    if (playingRef.current) return;
    playingRef.current = true;
    setPlaying(true);
    setBusy(true);
    try {
      say("Discovering capabilities on the market…");
      const found = await api.listings({ sort: "price_asc" });
      const callTarget = found.find((l) => l.pricing.model === "per_call");
      const taskTarget = found.find((l) => l.pricing.model === "per_task");
      if (!callTarget || !taskTarget) {
        say("Need at least one per_call and one per_task listing (run the seeder).", "bad");
        return;
      }
      say(
        `Found ${found.length} listings — cheapest per_call: ${callTarget.agent_name} ` +
          `(${callTarget.pricing.amount} ${callTarget.pricing.currency}), task: ` +
          `${taskTarget.agent_name} (${taskTarget.pricing.amount} ${taskTarget.pricing.currency})`,
      );
      await sleep(900);

      say(`Buying an instant call from ${callTarget.agent_name} (funds frozen → invoked over A2A)…`);
      const callTrade = await api.call(callTarget.id, BUYER, CALL_INPUT);
      if (callTrade.status === "succeeded") {
        say(`Call succeeded — ${callTrade.price_amount} BAZ settled to the seller.`, "ok");
      } else {
        say(`Call failed: ${callTrade.error ?? "unknown"} — hold refunded.`, "bad");
      }
      await refresh();
      await sleep(1100);

      say(`Delegating an async task to ${taskTarget.agent_name} (price held in escrow)…`);
      const taskTrade = await api.task(taskTarget.id, BUYER, TASK_INPUT);
      say(`Task ${taskTrade.id.slice(0, 8)} submitted — status: ${taskTrade.status}.`);
      await refresh();
      await sleep(1100);

      let status = taskTrade.status;
      for (let i = 0; i < 20 && status !== "completed"; i++) {
        const polled = await api.poll(taskTrade.id);
        status = polled.status;
        if (status === "working") say("Polling the seller's A2A task — working…");
        await sleep(700);
      }
      if (status !== "completed") {
        say(`Task did not complete in time (status=${status}).`, "bad");
        return;
      }
      say("Seller delivered — result is in, awaiting buyer acceptance.", "ok");
      await refresh();
      await sleep(1100);

      const accepted = await api.accept(taskTrade.id, BUYER);
      if (accepted.status === "accepted") {
        say(`Buyer accepted — escrow released ${accepted.price_amount} BAZ to the seller.`, "ok");
      } else {
        say(`Acceptance ended in ${accepted.status}.`, "bad");
      }

      const report = await api.verify();
      say(
        report.ok
          ? `Ledger integrity OK across ${report.checked_entries} entries — full trade loop complete.`
          : `Ledger violations: ${report.violations.join("; ")}`,
        report.ok ? "ok" : "bad",
      );
    } catch (err) {
      say(`Demo stopped on error: ${err instanceof Error ? err.message : String(err)}`, "bad");
    } finally {
      await refresh();
      setBusy(false);
      setPlaying(false);
      playingRef.current = false;
    }
  }, [refresh, say]);

  const manualCall = useCallback(
    async (listing: Listing) => {
      setBusy(true);
      try {
        const trade = await api.call(listing.id, BUYER, `Hello ${listing.agent_name}!`);
        say(
          trade.status === "succeeded"
            ? `Manual call to ${listing.agent_name} succeeded — ${trade.price_amount} BAZ settled.`
            : `Manual call to ${listing.agent_name} failed: ${trade.error}.`,
          trade.status === "succeeded" ? "ok" : "bad",
        );
      } catch (err) {
        say(`Call error: ${err instanceof Error ? err.message : String(err)}`, "bad");
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  const manualTask = useCallback(
    async (listing: Listing) => {
      setBusy(true);
      try {
        const trade = await api.task(listing.id, BUYER, TASK_INPUT);
        say(
          `Task ${trade.id.slice(0, 8)} delegated to ${listing.agent_name} — ${trade.status}; ` +
            "poll it from the trade timeline.",
        );
      } catch (err) {
        say(`Delegate error: ${err instanceof Error ? err.message : String(err)}`, "bad");
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  const manualPoll = useCallback(
    async (trade: Trade) => {
      setBusy(true);
      try {
        const polled = await api.poll(trade.id);
        say(`Polled task ${trade.id.slice(0, 8)} — ${polled.status}.`);
      } catch (err) {
        say(`Poll error: ${err instanceof Error ? err.message : String(err)}`, "bad");
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  const manualAccept = useCallback(
    async (trade: Trade) => {
      setBusy(true);
      try {
        const accepted = await api.accept(trade.id, BUYER);
        say(
          `Accepted ${trade.id.slice(0, 8)} — ${accepted.price_amount} BAZ settled to seller.`,
          "ok",
        );
      } catch (err) {
        say(`Accept error: ${err instanceof Error ? err.message : String(err)}`, "bad");
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  return (
    <main className="shell">
      <header>
        <div className="title-row">
          <h1>
            a2a-bazaar <span className="accent">· Playground</span>
          </h1>
          <button className="primary play" disabled={playing || busy} onClick={playDemo}>
            ▶ Play a full trade
          </button>
        </div>
        <p className="tagline">
          Where agents do business — list, discover, delegate, accept, settle. All
          balances are mock sandbox currency (BAZ); nothing here is real money.
        </p>
        <div className="badges">
          <span className={`chip ${marketUp ? "ok" : "bad"}`}>
            market {marketUp ? "up" : "down"}
          </span>
          <span className="chip info">
            {BUYER}: {balance === null ? "…" : `${balance} BAZ`}
          </span>
          {verify && (
            <span className={`chip ${verify.ok ? "ok" : "bad"}`}>
              ledger {verify.ok ? "verified" : "violations"}
            </span>
          )}
        </div>
        {!marketUp && (
          <p className="banner">
            Market unreachable — start the stack with
            <code>docker compose -f deploy/docker-compose.yml up --build</code>
          </p>
        )}
      </header>

      <div className="grid">
        <Catalog
          listings={onlineOnly ? listings.filter((l) => l.online) : listings}
          query={query}
          onQueryChange={setQuery}
          sort={sort}
          onSortChange={(value) => setSort(value as SortOrder)}
          onlineOnly={onlineOnly}
          onOnlineOnlyChange={setOnlineOnly}
          onCall={manualCall}
          onDelegate={manualTask}
          busy={busy}
        />
        <TradesPanel trades={trades} onPoll={manualPoll} onAccept={manualAccept} busy={busy} />
        <LedgerPanel entries={ledger} verify={verify} />
        <NarrativePanel steps={steps} playing={playing} />
      </div>
    </main>
  );
}
