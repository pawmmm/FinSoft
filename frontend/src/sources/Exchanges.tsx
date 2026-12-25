// Exchanges connected directly with a read-only API key (Kraken), shown with brokerages: connect one of the book's
// exchange accounts with a key already on this computer or a new key, see Kraken's value against the books.
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { date, get, money } from "../api";
import { localWrite } from "../local-write";
import { useBook } from "../books/BookContext";

type Connection = {
  id: string;
  account: string;
  exchange: string;
  status: "ok" | "error";
  error: string | null;
  last_sync_at: string | null;
  start: string | null;
  institution_value: string;
  books_value: string;
  difference: string;
  coins_differ: number;
  counts: Record<string, number>;
};
type Exchanges = { connections: Connection[]; found_keys: { id: string; label: string }[] };
type Choices = { accounts: { id: string; name: string; entity_id: string; subtype: string }[] };

function ConnectForm({ found, onDone }: { found: Exchanges["found_keys"]; onDone: () => void }) {
  const choices = useQuery({
    queryKey: ["questions", "choices", "bank"],
    queryFn: () => get<Choices>("/questions/choices?entity_id=any&kind=bank"),
  }).data;
  const owners = useBook().book?.owners ?? [];
  const accounts = (choices?.accounts ?? []).filter((a) => a.subtype === "crypto_exchange" && owners.includes(a.entity_id));
  const [account, setAccount] = useState("");
  const [source, setSource] = useState(found.length ? "found" : "new");
  const [keyRef, setKeyRef] = useState(found[0]?.id ?? "");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="exchange-form"
      aria-label="Connect Kraken"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          await localWrite(
            "/api/v1/exchanges",
            source === "found" ? { account_id: account, key_ref: keyRef } : { account_id: account, api_key: apiKey.trim(), api_secret: apiSecret.trim() },
          );
          onDone();
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <label>
        Your Kraken account
        <select value={account} onChange={(e) => setAccount(e.target.value)} required>
          <option value="">Choose…</option>
          {accounts.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
      </label>
      {found.length > 0 && (
        <label>
          Key
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="found">A key on this computer</option>
            <option value="new">A new read-only key</option>
          </select>
        </label>
      )}
      {source === "found" ? (
        <label>
          Key on this computer
          <select value={keyRef} onChange={(e) => setKeyRef(e.target.value)} required>
            {found.map((k) => (
              <option key={k.id} value={k.id}>
                {k.label}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <>
          <label>
            API key
            <input value={apiKey} onChange={(e) => setApiKey(e.target.value)} autoComplete="off" required maxLength={200} />
          </label>
          <label>
            Private key
            <input type="password" value={apiSecret} onChange={(e) => setApiSecret(e.target.value)} autoComplete="off" required maxLength={300} />
          </label>
        </>
      )}
      <button type="submit" className="primary-button small" disabled={busy || !account}>
        {busy ? "Connecting…" : "Connect"}
      </button>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      <p className="form-help">
        Use a key with query permissions only (funds, ledger entries, trades). It stays in this computer's secret store.
      </p>
    </form>
  );
}

export function Exchanges({ book, busy, act }: { book: string; busy: string; act: (label: string, run: () => Promise<unknown>) => Promise<void> }) {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ["exchanges", book], queryFn: () => get<Exchanges>(`/exchanges?book=${encodeURIComponent(book)}`) });
  const [connecting, setConnecting] = useState(false);
  if (!q.data) return null;
  const { connections, found_keys } = q.data;
  return (
    <div className="inst-item exchanges">
      <div className="inst-item-head">
        <h4>Kraken (direct)</h4>
        <span className="muted">Read-only API key · once a day at 5 AM</span>
        <span className="inst-item-actions">
          {connections.length > 0 && (
            <button type="button" className="link-button" disabled={!!busy} onClick={() => void act("exchanges", () => localWrite("/api/v1/exchanges/sync", {}))}>
              {busy === "exchanges" ? "Syncing…" : "Sync now"}
            </button>
          )}
          <button type="button" className="secondary small" onClick={() => setConnecting(!connecting)}>
            {connecting ? "Cancel" : "Connect Kraken"}
          </button>
        </span>
      </div>
      {connecting && (
        <ConnectForm
          found={found_keys}
          onDone={() => {
            setConnecting(false);
            void client.invalidateQueries();
          }}
        />
      )}
      {connections.length > 0 && (
        <table className="inst-table">
          <colgroup>
            <col className="c-account" />
            <col className="c-ledger" />
            <col className="c-money" />
            <col className="c-money" />
            <col className="c-money" />
            <col className="c-sync" />
          </colgroup>
          <thead>
            <tr>
              <th>Account</th>
              <th>Your account</th>
              <th className="number">Institution</th>
              <th className="number">Books</th>
              <th className="number">Difference</th>
              <th>Sync</th>
            </tr>
          </thead>
          <tbody>
            {connections.map((c) => {
              const attention = [
                c.counts.waiting ? `${c.counts.waiting} waiting` : null,
                c.counts.unsupported ? `${c.counts.unsupported} to enter by hand` : null,
                c.coins_differ ? `${c.coins_differ} coin${c.coins_differ > 1 ? "s" : ""} differ` : null,
              ].filter(Boolean);
              return (
                <tr key={c.id}>
                  <td>
                    {c.exchange}
                    <small>{c.status === "ok" ? (c.last_sync_at ? `Synced ${date(c.last_sync_at)}` : "Not synced yet") : `Error: ${c.error ?? ""}`}</small>
                    {attention.length > 0 && <small className="attention">{attention.join(" · ")}</small>}
                  </td>
                  <td>
                    {c.account}
                    <small>{c.start ? `new entries after ${date(c.start)}` : ""}</small>
                  </td>
                  <td className="number">{money(c.institution_value)}</td>
                  <td className="number">{money(c.books_value)}</td>
                  <td className={`number${c.difference !== "0" ? " negative" : ""}`}>{money(c.difference)}</td>
                  <td>
                    <button
                      type="button"
                      className="link-button"
                      disabled={!!busy}
                      onClick={() => {
                        if (window.confirm(`Disconnect Kraken from ${c.account}? What it posted stays in your books.`))
                          void act(`exchange:${c.id}`, () => localWrite(`/api/v1/exchanges/${encodeURIComponent(c.id)}/remove`, {}));
                      }}
                    >
                      Disconnect
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
