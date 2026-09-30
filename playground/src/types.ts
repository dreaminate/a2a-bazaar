/** Shapes returned by the a2a-bazaar market API (see market schemas). */

export type PricingModel = "per_call" | "per_task";

export interface Skill {
  id: string;
  name: string;
  description: string;
  tags: string[];
}

export interface Pricing {
  model: PricingModel;
  amount: number;
  currency: string;
}

export interface Listing {
  id: string;
  agent_name: string;
  description: string;
  endpoint_url: string;
  version: string;
  skills: Skill[];
  pricing: Pricing;
  status: "active" | "delisted";
  online: boolean;
  created_at: string;
  last_seen_at: string;
}

export type TradeKind = "call" | "task";

export type TradeStatus =
  | "pending"
  | "submitted"
  | "working"
  | "input_required"
  | "completed"
  | "succeeded"
  | "failed"
  | "accepted"
  | "rejected"
  | "canceled";

export interface Trade {
  id: string;
  kind: TradeKind;
  status: TradeStatus;
  listing_id: string;
  buyer_ref: string;
  budget_id: string | null;
  pricing_model: string;
  price_amount: number;
  currency: string;
  input: unknown;
  result: unknown;
  error: string | null;
  /** ordered seller A2A stream trace, e.g. ["task:working","artifact","status:completed"] */
  a2a_events: string[];
  accept_note: string | null;
  reject_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface LedgerEntry {
  seq: number;
  id: string;
  entry_type: "mint" | "hold" | "settle" | "refund";
  currency: string;
  amount: number;
  trade_id: string | null;
  debit: string;
  credit: string;
  memo: string;
  created_at: string;
}

export interface VerifyReport {
  ok: boolean;
  violations: string[];
  checked_entries: number;
  checked_accounts: number;
}

export interface Account {
  ref: string;
  kind: "buyer" | "seller";
  balance: number;
  currency: string;
}

export type BudgetStatus = "active" | "revoked";

export interface Budget {
  id: string;
  buyer_ref: string;
  listing_id: string | null;
  per_trade_limit: number;
  total_limit: number;
  auto_accept: boolean;
  status: BudgetStatus;
  spent_baz: number;
  remaining_baz: number;
  created_at: string;
  revoked_at: string | null;
}

/** Creation response only: the grant token appears here and nowhere else. */
export interface BudgetGrant extends Budget {
  grant_token: string;
}
