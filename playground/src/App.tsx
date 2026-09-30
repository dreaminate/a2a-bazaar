import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  loadCredentials,
  saveCredentials,
  type SortOrder,
} from "./api.ts";
import type { Budget, Listing, Trade, VerifyReport, LedgerEntry } from "./types.ts";
import type { NarrativeStep } from "./components/NarrativePanel.tsx";
import { BudgetPanel } from "./components/BudgetPanel.tsx";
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
const AUTO_INPUT = "an autonomous agent bought this inside a pre-authorized budget";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export default function App() {
  const [listings, setListings] = useState<Listing[]>([]);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [verify, setVerify] = useState<VerifyReport | null>(null);
  const [balance, setBalance] = useState<number | null>(null);
  const [budgets, setBudgets] = useState<Budget[]>([]);
  const [tokens, setTokens] = useState<Record<string, string>>({});
  const [marketUp, setMarketUp] = useState(true);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<SortOrder>("price_asc");
  const [onlineOnly, setOnlineOnly] = useState(false);
  const [steps, setSteps] = useState<NarrativeStep[]>([]);
  const [playing, setPlaying] = useState(false);
  const [busy, setBusy] = useState(false);
  const [claimed, setClaimed] = useState<boolean | null>(null);
  const [buyerDisabled, setBuyerDisabled] = useState(false);
  const [creds, setCreds] = useState(() => loadCredentials());
  const playingRef = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const [ls, ts, lg, vf, acc, bs] = await Promise.all([
        api.listings({ query, sort }),
        api.trades(),
        api.ledger(),
        api.verify(),
        api.account(BUYER),
        api.budgets(),
      ]);
      setListings(ls);
      setTrades(ts);
      setLedger(lg);
      setVerify(vf);
      setBalance(acc.balance);
      setBudgets(bs);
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

  useEffect(() => {
    // Track whether this playground buyer is a claimed identity.
    api
      .buyerStatus(BUYER)
      .then((s) => {
        setClaimed(s.claimed);
        setBuyerDisabled(s.disabled);
      })
      .catch(() => setClaimed(null));
  }, [creds]);

  const say = useCallback((text: string, tone: NarrativeStep["tone"] = "info") => {
    const at = new Date().toLocaleTimeString();
    setSteps((prev) => [...prev, { at, text, tone }]);
  }, []);

  const claimBuyer = useCallback(async () => {
    setBusy(true);
    try {
      const grant = await api.registerBuyer(BUYER);
      const next = { ref: BUYER, token: grant.api_token };
      saveCredentials(next);
      setCreds(next);
      setClaimed(true);
      say(
        `Buyer '${BUYER}' claimed — API token stored locally; every money operation now carries it.`,
        "ok",
      );
    } catch (err) {
      say(
        `Claim failed (${err instanceof Error ? err.message : String(err)}) — ` +
          "already claimed in an earlier session? Reset the market database to re-claim.",
        "bad",
      );
    } finally {
      setBusy(false);
    }
  }, [say]);

  const forgetBuyer = useCallback(() => {
    saveCredentials(null);
    setCreds(null);
    say(`Token forgotten — '${BUYER}' stays claimed at the market, requests go out bare.`);
  }, [say]);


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
      for (let i = 0; i < 20 && status !== "completed" && status !== "canceled"; i++) {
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

  const playOrchestrate = useCallback(async () => {
    if (playingRef.current) return;
    playingRef.current = true;
    setPlaying(true);
    setBusy(true);
    try {
      const found = await api.listings({ sort: "price_asc" });
      const callTarget = found.find((l) => l.pricing.model === "per_call");
      const taskTarget = found.find((l) => l.pricing.model === "per_task");
      if (!callTarget || !taskTarget) {
        say("Need per_call and per_task listings to orchestrate a chain.", "bad");
        return;
      }
      const taskPrice = taskTarget.pricing.amount;
      const callPrice = callTarget.pricing.amount;

      say("Orchestrating a two-seller pipeline inside one budget…");
      const grant = await api.createBudget({
        buyer_ref: BUYER,
        listing_id: null,
        per_trade_limit: taskPrice,
        total_limit: taskPrice + callPrice,
        auto_accept: true,
      });
      setTokens((prev) => ({ ...prev, [grant.id]: grant.grant_token }));
      say(
        `Budget: ${grant.total_limit} BAZ covers exactly step 1 (${taskTarget.agent_name}, ` +
          `${taskPrice} BAZ) + step 2 (${callTarget.agent_name}, ${callPrice} BAZ).`,
      );
      await refresh();
      await sleep(900);

      say(`Step 1 — ${taskTarget.agent_name} compresses the text (task, auto-accept)…`);
      const task = await api.budgetBuy(grant.id, grant.grant_token, taskTarget.id, TASK_INPUT);
      let status = task.status;
      for (let i = 0; i < 20 && status !== "accepted"; i++) {
        if (status === "rejected" || status === "failed" || status === "canceled") break;
        status = (await api.poll(task.id)).status;
        await sleep(700);
      }
      if (status !== "accepted") {
        say(`Step 1 ended in ${status} — pipeline stops, downstream step never runs.`, "bad");
        return;
      }
      const summary = (task.result as { summary?: string } | null)?.summary;
      if (!summary) {
        say("Step 1 delivered without a 'summary' field — cannot chain.", "bad");
        return;
      }
      say(`Step 1 delivered (${taskPrice} BAZ settled): “${summary.slice(0, 80)}…”`, "ok");
      await refresh();
      await sleep(900);

      say(`Step 2 — ${callTarget.agent_name} measures the summary ($0.summary wired in)…`);
      const measure = await api.budgetBuy(grant.id, grant.grant_token, callTarget.id, summary);
      const words = (measure.result as { words?: number } | null)?.words;
      if (measure.status === "succeeded" && typeof words === "number") {
        say(
          `Pipeline complete — the compressed text is ${words} words long; both sellers paid from one budget.`,
          "ok",
        );
      } else {
        say(`Step 2 ended in ${measure.status}.`, "bad");
      }

      const detail = await api.budgets().then((bs) => bs.find((b) => b.id === grant.id));
      if (detail) {
        say(`Budget: ${detail.spent_baz}/${detail.total_limit} BAZ spent — capacity exactly consumed.`);
      }
      const report = await api.verify();
      say(
        report.ok
          ? `Ledger integrity OK across ${report.checked_entries} entries — multi-seller chain settled honestly.`
          : `Ledger violations: ${report.violations.join("; ")}`,
        report.ok ? "ok" : "bad",
      );
    } catch (err) {
      say(`Orchestration stopped on error: ${err instanceof Error ? err.message : String(err)}`, "bad");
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

  const manualCancel = useCallback(
    async (trade: Trade) => {
      setBusy(true);
      try {
        const canceled = await api.cancel(trade.id, BUYER);
        say(
          `Canceled ${trade.id.slice(0, 8)} — ${canceled.price_amount} BAZ refunded from escrow` +
            " (remote seller told to stop, best-effort).",
          "ok",
        );
      } catch (err) {
        say(`Cancel error: ${err instanceof Error ? err.message : String(err)}`, "bad");
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  const manualAnswer = useCallback(
    async (trade: Trade, text: string) => {
      setBusy(true);
      try {
        const answered = await api.answer(trade.id, BUYER, text);
        say(
          answered.status === "input_required"
            ? `Answered ${trade.id.slice(0, 8)} — the seller asks for more input.`
            : `Answered ${trade.id.slice(0, 8)} — seller task now ${answered.status}.`,
          "info",
        );
      } catch (err) {
        say(`Answer error: ${err instanceof Error ? err.message : String(err)}`, "bad");
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  const createBudget = useCallback(
    async (form: {
      listingId: string | null;
      perTrade: number;
      total: number;
      autoAccept: boolean;
    }): Promise<Budget | null> => {
      setBusy(true);
      try {
        const grant = await api.createBudget({
          buyer_ref: BUYER,
          listing_id: form.listingId,
          per_trade_limit: form.perTrade,
          total_limit: form.total,
          auto_accept: form.autoAccept,
        });
        setTokens((prev) => ({ ...prev, [grant.id]: grant.grant_token }));
        const scope = form.listingId
          ? (listings.find((l) => l.id === form.listingId)?.agent_name ?? "listing")
          : "any listing";
        say(
          `Budget authorized — up to ${form.total} BAZ total, ${form.perTrade} BAZ per trade on ${scope}` +
            (form.autoAccept ? ", deliverables auto-accepted" : "") +
            ". Grant token issued once; keep it.",
          "ok",
        );
        return grant;
      } catch (err) {
        say(
          `Budget authorize error: ${err instanceof Error ? err.message : String(err)}`,
          "bad",
        );
        return null;
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [listings, refresh, say],
  );

  const budgetBuy = useCallback(
    async (budget: Budget, token: string, listingId: string | null) => {
      setBusy(true);
      try {
        const trade = await api.budgetBuy(budget.id, token, listingId, AUTO_INPUT);
        if (trade.kind === "call") {
          say(
            trade.status === "succeeded"
              ? `Agent bought a call for ${trade.price_amount} BAZ — settled inside the budget.`
              : `Agent call failed (${trade.error}) — refunded, budget capacity restored.`,
            trade.status === "succeeded" ? "ok" : "bad",
          );
        } else {
          say(
            `Agent delegated a task for ${trade.price_amount} BAZ — ${trade.status}; ` +
              (budget.auto_accept
                ? "the market will auto-accept the delivery."
                : "awaiting manual acceptance."),
          );
        }
      } catch (err) {
        say(`Budget buy error: ${err instanceof Error ? err.message : String(err)}`, "bad");
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  const revokeBudget = useCallback(
    async (budget: Budget) => {
      setBusy(true);
      try {
        await api.revokeBudget(budget.id, BUYER);
        say(`Budget ${budget.id.slice(0, 8)} revoked — the agent can no longer spend.`);
      } catch (err) {
        say(
          `Revoke error: ${err instanceof Error ? err.message : String(err)}`,
          "bad",
        );
      } finally {
        await refresh();
        setBusy(false);
      }
    },
    [refresh, say],
  );

  const playAutopilot = useCallback(async () => {
    if (playingRef.current) return;
    playingRef.current = true;
    setPlaying(true);
    setBusy(true);
    try {
      const found = await api.listings({ sort: "price_asc" });
      const callTarget = found.find((l) => l.pricing.model === "per_call");
      const taskTarget = found.find((l) => l.pricing.model === "per_task");
      if (!callTarget || !taskTarget) {
        say("Need per_call and per_task listings for the autopilot demo.", "bad");
        return;
      }
      const callPrice = callTarget.pricing.amount;
      const taskPrice = taskTarget.pricing.amount;

      say("Buyer pre-authorizes a budget — no human touches the loop after this…");
      const grant = await api.createBudget({
        buyer_ref: BUYER,
        listing_id: null,
        per_trade_limit: taskPrice,
        total_limit: 2 * callPrice + taskPrice,
        auto_accept: true,
      });
      setTokens((prev) => ({ ...prev, [grant.id]: grant.grant_token }));
      say(
        `Authorized ${grant.total_limit} BAZ total, ${grant.per_trade_limit} BAZ per trade, auto-accept on — token handed to the agent.`,
        "ok",
      );
      await refresh();
      await sleep(900);

      for (let i = 1; i <= 2; i++) {
        const trade = await api.budgetBuy(
          grant.id,
          grant.grant_token,
          callTarget.id,
          `${AUTO_INPUT} (pass ${i})`,
        );
        say(
          `Agent pass ${i}: bought ${callTarget.agent_name} for ${trade.price_amount} BAZ — settled.`,
          "ok",
        );
        await refresh();
        await sleep(800);
      }

      say(`Agent delegates ${taskTarget.agent_name} (${taskPrice} BAZ held in escrow)…`);
      const task = await api.budgetBuy(
        grant.id,
        grant.grant_token,
        taskTarget.id,
        TASK_INPUT,
      );
      let status = task.status;
      for (let i = 0; i < 20 && status !== "accepted"; i++) {
        if (status === "rejected" || status === "failed" || status === "canceled") break;
        const polled = await api.poll(task.id);
        status = polled.status;
        await sleep(700);
      }
      if (status === "accepted") {
        say("Seller delivered — the market auto-accepted and settled. No human in the loop.", "ok");
      } else {
        say(`Autopilot task ended in ${status}.`, "bad");
      }
      await refresh();
      await sleep(900);

      try {
        await api.budgetBuy(grant.id, grant.grant_token, callTarget.id, "one too many");
        say("Over-budget purchase unexpectedly went through.", "bad");
      } catch (err) {
        say(
          `One purchase too many refused by the market (${err instanceof Error ? err.message : "budget_exhausted"}) — the cap held.`,
          "info",
        );
      }
      try {
        await api.budgetBuy(grant.id, "forged-token", callTarget.id, "no");
      } catch {
        say("Forged grant token rejected — pre-authorization is gated.", "info");
      }

      await api.revokeBudget(grant.id, BUYER);
      say("Buyer revokes the budget; the agent's spending powers end.", "ok");

      const report = await api.verify();
      say(
        report.ok
          ? `Ledger integrity OK across ${report.checked_entries} entries — the agent spent exactly what was authorized.`
          : `Ledger violations: ${report.violations.join("; ")}`,
        report.ok ? "ok" : "bad",
      );
    } catch (err) {
      say(`Autopilot stopped on error: ${err instanceof Error ? err.message : String(err)}`, "bad");
    } finally {
      await refresh();
      setBusy(false);
      setPlaying(false);
      playingRef.current = false;
    }
  }, [refresh, say]);

  return (
    <main className="shell">
      <header>
        <div className="title-row">
          <h1>
            a2a-bazaar <span className="accent">· Playground</span>
          </h1>
          <div className="play-row">
            <button className="primary play" disabled={playing || busy} onClick={playDemo}>
              ▶ Play a full trade
            </button>
            <button
              className="play chain"
              disabled={playing || busy}
              onClick={playOrchestrate}
              title="Chain two sellers: summarize, then measure the summary — inside one budget"
            >
              ⛓ Orchestrate sellers
            </button>
          </div>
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
          <span className={`chip ${claimed ? "ok" : "warn"}`} title="Claimed buyers must present their API token for money operations">
            buyer {claimed === null ? "?" : claimed ? "claimed 🔒" : "unclaimed"}
          </span>
          {claimed && !creds && (
            <span className="chip bad" title="Reset the market database or claim a different ref">
              token missing
            </span>
          )}
          {buyerDisabled && (
            <span className="chip bad" title="Disabled identities cannot spend; revoking budgets still works">
              disabled
            </span>
          )}
          {claimed ? (
            <button className="tiny" disabled={busy} onClick={forgetBuyer}>
              forget token
            </button>
          ) : (
            <button className="tiny" disabled={busy || claimed === null} onClick={claimBuyer}>
              🔑 claim {BUYER}
            </button>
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
        <BudgetPanel
          budgets={budgets}
          listings={listings}
          tokens={tokens}
          busy={busy}
          playing={playing}
          onCreate={createBudget}
          onBuy={budgetBuy}
          onRevoke={revokeBudget}
          onAutopilot={playAutopilot}
        />
        <TradesPanel
          trades={trades}
          onPoll={manualPoll}
          onAccept={manualAccept}
          onCancel={manualCancel}
          onAnswer={manualAnswer}
          busy={busy}
        />
        <LedgerPanel entries={ledger} verify={verify} />
        <NarrativePanel steps={steps} playing={playing} />
      </div>
    </main>
  );
}
