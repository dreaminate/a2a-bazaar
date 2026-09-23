import type { Listing } from "../types.ts";

interface CatalogProps {
  listings: Listing[];
  query: string;
  onQueryChange: (value: string) => void;
  sort: string;
  onSortChange: (value: string) => void;
  onlineOnly: boolean;
  onOnlineOnlyChange: (value: boolean) => void;
  onCall: (listing: Listing) => void;
  onDelegate: (listing: Listing) => void;
  busy: boolean;
}

export function Catalog({
  listings,
  query,
  onQueryChange,
  sort,
  onSortChange,
  onlineOnly,
  onOnlineOnlyChange,
  onCall,
  onDelegate,
  busy,
}: CatalogProps) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Market catalog</h2>
        <span className="count">{listings.length} listings</span>
      </div>
      <div className="controls">
        <input
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder="Search capabilities…"
          aria-label="Search listings"
        />
        <select
          value={sort}
          onChange={(e) => onSortChange(e.target.value)}
          aria-label="Sort listings"
        >
          <option value="newest">Newest</option>
          <option value="price_asc">Price ↑</option>
          <option value="price_desc">Price ↓</option>
        </select>
        <label className="inline">
          <input
            type="checkbox"
            checked={onlineOnly}
            onChange={(e) => onOnlineOnlyChange(e.target.checked)}
          />
          online only
        </label>
      </div>
      <div className="cards">
        {listings.length === 0 && (
          <p className="empty">No listings match. Seed sellers or adjust filters.</p>
        )}
        {listings.map((listing) => (
          <article key={listing.id} className="card listing" data-online={listing.online}>
            <div className="listing-top">
              <span className={`dot ${listing.online ? "on" : "off"}`} title={listing.online ? "online" : "stale"} />
              <strong>{listing.agent_name}</strong>
              <span className="price">
                {listing.pricing.amount} {listing.pricing.currency}
                <em className={`model ${listing.pricing.model}`}>
                  /{listing.pricing.model === "per_call" ? "call" : "task"}
                </em>
              </span>
            </div>
            <p className="listing-desc">{listing.description}</p>
            <div className="tags">
              {listing.skills.flatMap((s) => s.tags).map((tag) => (
                <span key={tag} className="tag">
                  {tag}
                </span>
              ))}
            </div>
            <div className="listing-actions">
              {listing.pricing.model === "per_call" ? (
                <button disabled={busy} onClick={() => onCall(listing)}>
                  Buy call
                </button>
              ) : (
                <button disabled={busy} onClick={() => onDelegate(listing)}>
                  Delegate task
                </button>
              )}
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
