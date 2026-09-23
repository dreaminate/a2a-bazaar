/** Typed client for the market API. All paths go through the /api proxy. */

import type {
  Account,
  LedgerEntry,
  Listing,
  Trade,
  VerifyReport,
} from "./types.ts";

const BASE = "/api";

async function get<T>(path: string): Promise<T> {
  const resp = await fetch(`${BASE}${path}`);
  if (!resp.ok) throw new Error(`GET ${path} -> HTTP ${resp.status}`);
  return (await resp.json()) as T;
}

async function post<T>(path: string, body?: unknown): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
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
};
