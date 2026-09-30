/** Typed client for the market API. All paths go through the /api proxy. */

import type {
  Account,
  Budget,
  BudgetGrant,
  LedgerEntry,
  Listing,
  Trade,
  VerifyReport,
} from "./types.ts";

const BASE = "/api";

/** Bearer credentials for a claimed buyer identity, persisted locally. */
export interface BuyerCredentials {
  ref: string;
  token: string;
}

const CREDS_KEY = "bazaar.buyer";

export function loadCredentials(): BuyerCredentials | null {
  try {
    const raw = localStorage.getItem(CREDS_KEY);
    return raw ? (JSON.parse(raw) as BuyerCredentials) : null;
  } catch {
    return null;
  }
}

export function saveCredentials(creds: BuyerCredentials | null): void {
  if (creds) localStorage.setItem(CREDS_KEY, JSON.stringify(creds));
  else localStorage.removeItem(CREDS_KEY);
}

function authHeaders(): Record<string, string> {
  const creds = loadCredentials();
  return creds ? { Authorization: `Bearer ${creds.token}` } : {};
}

async function get<T>(path: string): Promise<T> {
  // Claimed-buyer money reads (accounts, budgets) need the token too.
  const resp = await fetch(`${BASE}${path}`, { headers: authHeaders() });
  if (!resp.ok) throw new Error(`GET ${path} -> HTTP ${resp.status}`);
  return (await resp.json()) as T;
}

async function post<T>(path: string, body?: unknown): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders() },
    body: JSON.stringify(body ?? {}),
  });
  const text = await resp.text();
  if (!resp.ok) {
    let code = `HTTP ${resp.status}`;
    try {
      code = `${JSON.parse(text)?.error?.code ?? code}`;
    } catch {
      /* keep HTTP code */
    }
    throw new Error(`POST ${path} -> ${code}`);
  }
  return JSON.parse(text) as T;
}

export type SortOrder = "newest" | "price_asc" | "price_desc";

export const api = {
  listings(params: { query?: string; sort?: SortOrder } = {}): Promise<Listing[]> {
    const search = new URLSearchParams();
    if (params.query) search.set("query", params.query);
    if (params.sort) search.set("sort", params.sort);
    const qs = search.toString();
    return get<{ items: Listing[] }>(`/listings${qs ? `?${qs}` : ""}`).then(
      (r) => r.items,
    );
  },

  trades(): Promise<Trade[]> {
    return get<{ items: Trade[] }>("/trades").then((r) => r.items);
  },

  ledger(): Promise<LedgerEntry[]> {
    return get<{ items: LedgerEntry[] }>("/ledger").then((r) => r.items);
  },

  verify(): Promise<VerifyReport> {
    return get<VerifyReport>("/ledger/verify");
  },

  account(ref: string): Promise<Account> {
    return get<Account>(`/accounts/${encodeURIComponent(ref)}`);
  },

  call(listingId: string, buyer: string, input: unknown): Promise<Trade> {
    return post<Trade>("/trades/calls", {
      listing_id: listingId,
      buyer_ref: buyer,
      input,
    });
  },

  task(listingId: string, buyer: string, input: unknown): Promise<Trade> {
    return post<Trade>("/trades/tasks", {
      listing_id: listingId,
      buyer_ref: buyer,
      input,
    });
  },

  poll(tradeId: string): Promise<Trade> {
    return post<Trade>(`/trades/tasks/${tradeId}/poll`);
  },

  accept(tradeId: string, buyer: string): Promise<Trade> {
    return post<Trade>(`/trades/tasks/${tradeId}/accept`, { buyer_ref: buyer });
  },

  reject(tradeId: string, buyer: string): Promise<Trade> {
    return post<Trade>(`/trades/tasks/${tradeId}/reject`, { buyer_ref: buyer });
  },

  cancel(tradeId: string, buyer: string): Promise<Trade> {
    return post<Trade>(`/trades/tasks/${tradeId}/cancel`, { buyer_ref: buyer });
  },

  answer(tradeId: string, buyer: string, input: unknown): Promise<Trade> {
    return post<Trade>(`/trades/tasks/${tradeId}/input`, {
      buyer_ref: buyer,
      input,
    });
  },

  budgets(): Promise<Budget[]> {
    return get<{ items: Budget[] }>("/budgets").then((r) => r.items);
  },

  createBudget(body: {
    buyer_ref: string;
    listing_id: string | null;
    per_trade_limit: number;
    total_limit: number;
    auto_accept: boolean;
  }): Promise<BudgetGrant> {
    return post<BudgetGrant>("/budgets", body);
  },

  budgetBuy(
    budgetId: string,
    grantToken: string,
    listingId: string | null,
    input: unknown,
  ): Promise<Trade> {
    return post<Trade>(`/budgets/${budgetId}/buy`, {
      grant_token: grantToken,
      listing_id: listingId,
      input,
    });
  },

  revokeBudget(budgetId: string, buyer: string): Promise<Budget> {
    return post<Budget>(`/budgets/${budgetId}/revoke`, { buyer_ref: buyer });
  },

  buyerStatus(
    ref: string,
  ): Promise<{ ref: string; claimed: boolean; disabled: boolean }> {
    return get<{ ref: string; claimed: boolean; disabled: boolean }>(
      `/buyers/${encodeURIComponent(ref)}`,
    );
  },

  registerBuyer(ref: string): Promise<{ ref: string; api_token: string }> {
    return post<{ ref: string; api_token: string }>("/buyers", { ref });
  },
};
