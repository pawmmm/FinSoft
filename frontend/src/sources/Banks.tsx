// Institution accounts through Plaid, for one book: Plaid's keys (kept in the secret store, never shown again),
// three groups — banks and cards, mortgages and loans, brokerages and exchanges — each connected with Plaid Link,
// each institution's accounts mapped to one of yours, and the balance check (institution against the books).
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { date, dateTime, get, money } from "../api";
import { localWrite } from "../local-write";
import { Exchanges } from "./Exchanges";
import { useBook } from "../books/BookContext";
import { Empty, Section } from "../ui/Layout";

type BankAccount = {
  id: string;
  name: string | null;
  official_name: string | null;
  mask: string | null;
  type: string | null;
  subtype: string | null;
  mode: "on" | "off";
  ignored: number;
  account_id: string | null;
  ledger_account: { id: string; name: string; entity: string } | null;
  suggestion: string | null;
  start: string | null;
  institution_balance: string | null;
  ledger_balance: string | null;
  difference: string | null;
  pending: string;
  balance_at: string | null;
  /** The latest transaction date the institution has sent for this account */
  newest: string | null;
  counts: Record<string, number>;
  card_numbers?: { last4: string; note: string | null }[];
  loan?: {
    kind: string;
    rate: number | null;
    escrow_balance: number | null;
    next_payment_due: string | null;
    next_payment: number | null;
    last_payment_date: string | null;
    last_payment: number | null;
    maturity: string | null;
    past_due: number | null;
  };
  holdings?: { positions: Position[]; books_cash: string; broker_cash: string; cash_matches: boolean; differ: number };
};
type Position = {
  security: string | null;
  name: string | null;
  broker_quantity: string;
  books_quantity: string | null;
  price: string | null;
  value: string | null;
  broker_cost: string | null;
  lots_cost: string | null;
  lots_quantity: string | null;
  matches: boolean;
};
type Product = "transactions" | "liabilities" | "investments";
type Item = {
  id: string;
  institution: string | null;
  environment: string;
  status: "ok" | "login_required" | "error";
  error: string | null;
  update_status: string | null;
  last_sync_at: string | null;
  /** When Plaid last fetched fresh data from the institution (a sync only receives what Plaid has) */
  bank_updated_at: string | null;
  /** When Plaid's own attempt at the institution last failed; later than bank_updated_at: Plaid cannot reach it */
  bank_failed_at: string | null;
  product: Product;
  accounts: BankAccount[];
  elsewhere?: number;
};
type Banks = { configured: boolean; environment: string | null; items: Item[] };
type Choices = {
  accounts: { id: string; name: string; entity_id: string; entity: string; subtype: string }[];
  entities: { id: string; name: string; kind: string }[];
  /** Accounts of other books (an account of another owner on the same sign-in, e.g. a company's) */
  others?: { id: string; name: string; entity_id: string; entity: string; subtype: string }[];
};
type PlaidHandler = { open: () => void; destroy: () => void };
declare global {
  interface Window {
    Plaid?: {
      create: (config: {
        token: string;
        onSuccess: (publicToken: string, metadata: { institution?: { institution_id?: string; name?: string } }) => void;
        onExit: (error: { display_message?: string; error_message?: string } | null) => void;
      }) => PlaidHandler;
    };
  }
}

const PLAID_SCRIPT = "https://cdn.plaid.com/link/v2/stable/link-initialize.js";

function loadPlaid(): Promise<NonNullable<Window["Plaid"]>> {
  if (window.Plaid) return Promise.resolve(window.Plaid);
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = PLAID_SCRIPT;
    script.async = true;
    script.onload = () => (window.Plaid ? resolve(window.Plaid) : reject(new Error("Plaid Link did not load.")));
    script.onerror = () => reject(new Error("Plaid Link could not be loaded. Check the internet connection."));
    document.head.appendChild(script);
  });
}

async function openLink(
  itemId: string | null,
  product: Product,
): Promise<{ publicToken: string; institution?: { institution_id?: string; name?: string } } | null> {
  const { link_token } = await localWrite<{ link_token: string }>("/api/v1/banks/link-token", itemId ? { item_id: itemId } : { product });
  const plaid = await loadPlaid();
  return new Promise((resolve, reject) => {
    const handler = plaid.create({
      token: link_token,
      onSuccess: (publicToken, metadata) => {
        handler.destroy();
        resolve({ publicToken, institution: metadata.institution });
      },
      onExit: (error) => {
        handler.destroy();
        if (error) reject(new Error(error.display_message || error.error_message || "Plaid Link closed with an error."));
        else resolve(null);
      },
    });
    handler.open();
  });
}

export function KeysForm({ onDone, environment }: { onDone: () => void; environment: string | null }) {
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [env, setEnv] = useState(environment ?? "production");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="bank-keys"
      aria-label="Plaid keys"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          await localWrite("/api/v1/banks/keys", { client_id: clientId.trim(), secret: secret.trim(), environment: env }, "PUT");
          onDone();
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <label>
        Client ID
        <input value={clientId} onChange={(e) => setClientId(e.target.value)} autoComplete="off" required maxLength={64} />
      </label>
      <label>
        Secret
        <input type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="off" required maxLength={64} />
      </label>
      <label>
        Environment
        <select value={env} onChange={(e) => setEnv(e.target.value)}>
          <option value="production">Production (your banks)</option>
          <option value="sandbox">Sandbox (Plaid's test bank)</option>
        </select>
      </label>
      <button type="submit" className="primary-button" disabled={busy}>
        {busy ? "Saving…" : "Save keys"}
      </button>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      <p className="form-help">From dashboard.plaid.com → Developers → Keys. Kept in the secret store; never shown again.</p>
    </form>
  );
}

function MapAccount({ a, choices, onDone }: { a: BankAccount; choices: Choices | undefined; onDone: () => void }) {
  const want = a.type === "credit" ? "credit_card" : a.type === "loan" ? "loan" : a.type === "investment" ? "investment" : "bank";
  const [target, setTarget] = useState(a.suggestion ?? "");
  const fits = (subtype: string) =>
    subtype === want ||
    (want === "investment" && subtype === "crypto_exchange") ||                    // a brokerage or a crypto exchange
    ((want === "bank" || want === "credit_card") && subtype === "cash");
  const [name, setName] = useState(a.name ?? "");
  const [entity, setEntity] = useState("");
  const owners = choices?.entities ?? [];
  const owner = entity || (owners.find((x) => x.kind === "individual") ?? owners[0])?.id || "";
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const options = (choices?.accounts ?? []).filter((c) => fits(c.subtype));
  const others = (choices?.others ?? []).filter((c) => fits(c.subtype));
  const otherOwners = [...new Set(others.map((c) => c.entity))];
  return (
    <form
      className="bank-map"
      aria-label={`Map ${a.name}`}
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          const body = target === "new" ? { new: { name: name.trim(), entity_id: owner } } : { account_id: target };
          await localWrite(`/api/v1/banks/accounts/${encodeURIComponent(a.id)}`, body, "PUT");
          onDone();
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <select aria-label={`Ledger account for ${a.name}`} value={target} onChange={(e) => setTarget(e.target.value)} required>
        <option value="">Choose your account…</option>
        <option value="new">A new account…</option>
        {options.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}
          </option>
        ))}
        {otherOwners.map((owner) => (
          <optgroup key={owner} label={`Another book: ${owner}`}>
            {others
              .filter((c) => c.entity === owner)
              .map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
          </optgroup>
        ))}
      </select>
      {target === "new" && (
        <>
          <input aria-label="New account name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={80} />
          {owners.length > 1 && (
            <select aria-label="Owner" value={owner} onChange={(e) => setEntity(e.target.value)}>
              {owners.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.name}
                </option>
              ))}
            </select>
          )}
        </>
      )}
      <button type="submit" disabled={busy || !target}>
        {busy ? "Saving…" : "Connect"}
      </button>
      <button
        type="button"
        className="link-button"
        disabled={busy}
        title="Not part of these books (for example a company's account on the same sign-in)"
        onClick={async () => {
          setBusy(true);
          setError("");
          try {
            await localWrite(`/api/v1/banks/accounts/${encodeURIComponent(a.id)}`, { ignored: true }, "PUT");
            onDone();
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        Ignore
      </button>
      {error && (
        <span className="edit-error" role="alert">
          {error}
        </span>
      )}
    </form>
  );
}

function LoanLine({ loan }: { loan: NonNullable<BankAccount["loan"]> }) {
  const parts = [
    loan.rate != null ? `${loan.rate}%` : null,
    loan.next_payment != null
      ? `next ${money(String(loan.next_payment))}${loan.next_payment_due ? ` due ${date(loan.next_payment_due)}` : ""}`
      : null,
    loan.past_due ? `past due ${money(String(loan.past_due))}` : null,
  ].filter(Boolean);
  return parts.length ? <small>{parts.join(" · ")}</small> : null;
}

// A sync brings in what Plaid has already collected from an institution; Plaid collects on its own schedule (its
// documentation: one to four times a day, in practice every few days for some institutions). So an institution's
// data being days old is not by itself a fault. It needs attention when Plaid's own latest attempt failed, or when
// nothing has come for this long.
const STALLED_DAYS = 7;
// After a sync: institutions whose data at Plaid is older than this had nothing newer to bring in.
const BEHIND_HOURS = 24;

const age = (at: string) => Date.now() - new Date(at).getTime();

// When Plaid's latest attempt at the institution failed after its last successful fetch (else null).
function failedSince(item: Item) {
  const { bank_updated_at: ok, bank_failed_at: failed } = item;
  return failed && (!ok || new Date(failed).getTime() > new Date(ok).getTime()) ? failed : null;
}

// How current an account's data is: when the institution's data was last collected (by Plaid, or FinSoft's own
// sync where Plaid does not say), and the newest transaction it has sent.
function Updated({ item, a }: { item: Item; a: BankAccount }) {
  const at = item.bank_updated_at ?? item.last_sync_at;
  if (!at) return <span className="muted">—</span>;
  const failed = failedSince(item);
  const name = item.institution ?? "the institution";
  const help = [
    item.bank_updated_at ? `Plaid last collected ${name}'s data: ${dateTime(item.bank_updated_at)}` : null,
    failed ? `Plaid's latest attempt to reach ${name} failed: ${dateTime(failed)}` : null,
    item.last_sync_at ? `FinSoft last synced (brought in what Plaid had): ${dateTime(item.last_sync_at)}` : null,
    a.newest ? `Last transaction: ${date(a.newest)}` : null,
  ]
    .filter(Boolean)
    .join("\n");
  return (
    <span className="inst-updated" title={help}>
      <span className={failed || age(at) > STALLED_DAYS * 86400_000 ? "attention" : undefined}>{dateTime(at)}</span>
      {a.newest && <small>last transaction {date(a.newest)}</small>}
    </span>
  );
}

// What "Sync now" did, said where it would otherwise look as if nothing happened: the time by an account is when
// Plaid collected the institution's data, which a sync does not change.
function SyncResult({ at, items }: { at: Date; items: Item[] }) {
  const behind = [
    ...new Set(
      items
        .filter((i) => i.status === "ok" && i.bank_updated_at && age(i.bank_updated_at) > BEHIND_HOURS * 3600_000)
        .map((i) => i.institution ?? "an institution"),
    ),
  ];
  const time = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" }).format(at);
  return (
    <p className="muted inst-synced" role="status">
      Synced at {time}.
      {behind.length > 0 &&
        ` Plaid has nothing newer yet from ${new Intl.ListFormat("en-US", { type: "conjunction" }).format(behind)}: a sync brings in what Plaid has collected, and the time by each account shows when that was.`}
    </p>
  );
}

function Counts({ counts }: { counts: Record<string, number> }) {
  const parts = [
    ["question", "to answer"],
    ["waiting", "waiting"],
    ["unsupported", "to enter by hand"],
    ["unmapped", "waiting for mapping"],
  ]
    .filter(([k]) => counts[k])
    .map(([k, label]) => `${counts[k]} ${label}`);
  return parts.length ? <small className="attention">{parts.join(" · ")}</small> : null;
}

const GROUPS: { product: Product; title: string; connect: string; none: string }[] = [
  { product: "transactions", title: "Banks and cards", connect: "Connect a bank or card", none: "No bank or card connected." },
  { product: "liabilities", title: "Mortgages and loans", connect: "Connect a mortgage or loan", none: "No mortgage or loan connected." },
  {
    product: "investments",
    title: "Brokerages and exchanges",
    connect: "Connect a brokerage or exchange",
    none: "No brokerage or exchange connected.",
  },
];

type Act = (label: string, run: () => Promise<unknown>) => Promise<void>;

// Other numbers a card is used under (a virtual card, a reissued card): a purchase paid with one matches this account.
function CardNumbers({ a, busy, act }: { a: BankAccount; busy: string; act: Act }) {
  const [adding, setAdding] = useState(false);
  const [last4, setLast4] = useState("");
  const [note, setNote] = useState("");
  const url = `/api/v1/banks/accounts/${encodeURIComponent(a.id)}/card-numbers`;
  const numbers = a.card_numbers ?? [];
  return (
    <div className="card-numbers">
      {numbers.map((c) => (
        <small key={c.last4}>
          Also used as ••{c.last4}
          {c.note ? ` (${c.note})` : ""}{" "}
          <button
            type="button"
            className="link-button"
            aria-label={`Remove ••${c.last4}`}
            disabled={!!busy}
            onClick={() => {
              if (window.confirm(`Remove ••${c.last4} from ${a.name ?? "this account"}? Purchases paid with it will no longer match here.`))
                void act(`card:${a.id}`, () => localWrite(url, { last4: c.last4, remove: true }, "PUT"));
            }}
          >
            Remove
          </button>
        </small>
      ))}
      {adding ? (
        <form
          className="card-number-form"
          onSubmit={(e) => {
            e.preventDefault();
            void act(`card:${a.id}`, async () => {
              await localWrite(url, { last4, note: note.trim() || null }, "PUT");
              setAdding(false);
              setLast4("");
              setNote("");
            });
          }}
        >
          <input
            aria-label="Last 4 digits"
            inputMode="numeric"
            pattern="[0-9]{4}"
            maxLength={4}
            required
            placeholder="1234"
            value={last4}
            onChange={(e) => setLast4(e.target.value.replace(/\D/g, ""))}
          />
          <input aria-label="What it is" maxLength={40} placeholder="e.g. virtual card" value={note} onChange={(e) => setNote(e.target.value)} />
          <button type="submit" className="secondary small" disabled={!!busy || last4.length !== 4}>
            Add
          </button>
          <button type="button" className="link-button" onClick={() => setAdding(false)}>
            Cancel
          </button>
        </form>
      ) : (
        <button type="button" className="link-button small" disabled={!!busy} onClick={() => setAdding(true)}>
          Add another card number
        </button>
      )}
    </div>
  );
}

function Institution({ item, choices, busy, act, connect }: {
  item: Item;
  choices: Choices | undefined;
  busy: string;
  act: Act;
  connect: (itemId: string | null, product?: Product) => Promise<void>;
}) {
  const client = useQueryClient();
  const shown = item.accounts.filter((a) => !a.ignored);
  const ignored = item.accounts.filter((a) => a.ignored);
  const state =
    item.status === "ok"
      ? item.last_sync_at
        ? `Synced ${dateTime(item.last_sync_at)}${
            item.product === "transactions" && item.update_status !== "HISTORICAL_UPDATE_COMPLETE" ? " · history still arriving" : ""
          }`
        : "Not synced yet"
      : item.status === "login_required"
        ? "Sign-in needed"
        : `Error: ${item.error ?? ""}`;
  const failed = item.status === "ok" ? failedSince(item) : null;
  return (
    <div className="inst-item">
      <div className="inst-item-head">
        <h4>{item.institution ?? "Institution"}</h4>
        <span className={item.status === "ok" ? "muted" : "negative"}>
          {state}
          {item.environment === "sandbox" ? " · sandbox" : ""}
        </span>
        {failed && <span className="attention">Plaid's last attempt to collect its data failed ({dateTime(failed)})</span>}
        <span className="inst-item-actions">
          {item.status !== "ok" && (
            <button type="button" className="secondary small" disabled={!!busy} onClick={() => void connect(item.id)}>
              Sign in again
            </button>
          )}
          <button
            type="button"
            className="link-button"
            disabled={!!busy}
            onClick={() => {
              if (window.confirm(`Disconnect ${item.institution ?? "this institution"}? What it posted stays in your books.`))
                void act(`remove:${item.id}`, () => localWrite(`/api/v1/banks/items/${encodeURIComponent(item.id)}/remove`, {}));
            }}
          >
            Disconnect
          </button>
        </span>
      </div>
      {shown.length > 0 && (
        <table className="inst-table">
          <colgroup>
            <col className="c-account" />
            <col className="c-ledger" />
            <col className="c-money" />
            <col className="c-money" />
            <col className="c-money" />
            <col className="c-updated" />
            <col className="c-sync" />
          </colgroup>
          <thead>
            <tr>
              <th>Account</th>
              <th>Your account</th>
              <th className="number">Institution</th>
              <th className="number">Books</th>
              <th className="number">Difference</th>
              <th title="When Plaid last collected the institution's data. A sync brings in what Plaid has collected; it does not make Plaid collect again.">
                Data as of
              </th>
              <th>Sync</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((a) => (
              <tr key={a.id}>
                <td>
                  {a.name ?? "Account"}
                  {a.mask ? <span className="muted"> ••{a.mask}</span> : null}
                  {a.loan ? <LoanLine loan={a.loan} /> : <Counts counts={a.counts} />}
                </td>
                <td>
                  {a.ledger_account ? (
                    <>
                      {a.ledger_account.name}
                      {(a.type === "credit" || a.type === "depository") && <CardNumbers a={a} busy={busy} act={act} />}
                    </>
                  ) : (
                    <MapAccount a={a} choices={choices} onDone={() => void client.invalidateQueries()} />
                  )}
                </td>
                <td className="number">{money(a.institution_balance)}</td>
                <td className="number">{a.ledger_balance == null ? "—" : money(a.ledger_balance)}</td>
                <td className={`number${a.difference && a.difference !== "0" ? " negative" : ""}`}>
                  {a.difference == null ? "—" : money(a.difference)}
                  {a.pending !== "0" && <small>pending {money(a.pending)}</small>}
                </td>
                <td>
                  <Updated item={item} a={a} />
                </td>
                <td>
                  <select
                    aria-label={`Sync ${a.name}`}
                    value={a.mode}
                    disabled={!!busy}
                    onChange={(e) =>
                      void act(`mode:${a.id}`, () =>
                        localWrite(
                          `/api/v1/banks/accounts/${encodeURIComponent(a.id)}`,
                          e.target.value === "ignore" ? { ignored: true } : { mode: e.target.value },
                          "PUT",
                        ),
                      )
                    }
                  >
                    <option value="on">On</option>
                    <option value="off">Paused</option>
                    <option value="ignore">Ignore</option>
                  </select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {(ignored.length > 0 || !!item.elsewhere) && (
        <div className="inst-foot muted">
          {item.elsewhere ? `${item.elsewhere} account${item.elsewhere > 1 ? "s" : ""} in another book. ` : ""}
          {ignored.length > 0 && (
            <details className="bank-ignored">
              <summary>Ignored accounts ({ignored.length})</summary>
              <ul>
                {ignored.map((a) => (
                  <li key={a.id}>
                    {a.name ?? "Account"} {a.mask ? `••${a.mask}` : ""}{" "}
                    <button
                      type="button"
                      className="link-button"
                      disabled={!!busy}
                      onClick={() =>
                        void act(`restore:${a.id}`, () =>
                          localWrite(`/api/v1/banks/accounts/${encodeURIComponent(a.id)}`, { ignored: false }, "PUT"),
                        )
                      }
                    >
                      Restore
                    </button>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </div>
  );
}

export function InstitutionAccounts({ book }: { book: string }) {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ["banks", book], queryFn: () => get<Banks>(`/banks?book=${encodeURIComponent(book)}`) });
  const owners = useBook().book?.owners;
  const all = useQuery({
    queryKey: ["questions", "choices", "bank"],
    // accounts and owners (no categories are needed here)
    queryFn: () => get<Choices>("/questions/choices?entity_id=any&kind=bank"),
    enabled: !!q.data?.configured,
  }).data;
  // this book's accounts and owners first; other books' accounts offered separately
  const choices =
    all && owners
      ? {
          ...all,
          accounts: all.accounts.filter((a) => owners.includes(a.entity_id)),
          entities: all.entities.filter((e) => owners.includes(e.id)),
          others: all.accounts.filter((a) => !owners.includes(a.entity_id)),
        }
      : all;
  const [editingKeys, setEditingKeys] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [syncedAt, setSyncedAt] = useState<Date | null>(null);    // "Sync now" finished then (this visit)
  const refresh = () => client.invalidateQueries();
  if (q.isPending) return null;
  if (q.isError)
    return (
      <Section title="Institution accounts">
        <Empty>{q.error.message}</Empty>
      </Section>
    );
  const data = q.data;

  const act: Act = async (label, run) => {
    setBusy(label);
    setError("");
    try {
      await run();
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  const connect = (itemId: string | null, product: Product = "transactions") =>
    act(itemId ? `relink:${itemId}` : `connect:${product}`, async () => {
      const result = await openLink(itemId, product);
      if (!result) return;
      if (itemId) await localWrite("/api/v1/banks/sync", {});
      else await localWrite("/api/v1/banks/items", { public_token: result.publicToken, institution: result.institution ?? null, product, book });
    });

  return (
    <Section
      title="Institution accounts"
      meta="Through Plaid, daily at 5 AM. Balances are checked against the books."
      className="institutions"
      tools={
        data.configured &&
        !editingKeys && (
          <>
            {data.items.length > 0 && (
              <button
                type="button"
                className="secondary"
                disabled={!!busy}
                onClick={() =>
                  void act("sync", async () => {
                    await localWrite("/api/v1/banks/sync", {});
                    setSyncedAt(new Date());
                  })
                }
              >
                {busy === "sync" ? "Syncing…" : "Sync now"}
              </button>
            )}
            <button type="button" className="link-button" onClick={() => setEditingKeys(true)}>
              Plaid keys ({data.environment})
            </button>
          </>
        )
      }
    >
      {(!data.configured || editingKeys) && (
        <KeysForm
          environment={data.environment}
          onDone={() => {
            setEditingKeys(false);
            void refresh();
          }}
        />
      )}
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      {syncedAt && !busy && !error && <SyncResult at={syncedAt} items={data.items} />}
      {data.configured &&
        GROUPS.map((g) => {
          const items = data.items.filter((i) => i.product === g.product);
          return (
            <div key={g.product} className="inst-group" role="group" aria-label={g.title}>
              <div className="inst-group-head">
                <h3>{g.title}</h3>
                <button type="button" className="secondary small" disabled={!!busy} onClick={() => void connect(null, g.product)}>
                  {busy === `connect:${g.product}` ? "Connecting…" : g.connect}
                </button>
              </div>
              {items.length === 0 && g.product !== "investments" ? (
                <p className="muted inst-none">{g.none}</p>
              ) : (
                items.map((item) => <Institution key={item.id} item={item} choices={choices} busy={busy} act={act} connect={connect} />)
              )}
              {g.product === "investments" && <Exchanges book={book} busy={busy} act={act} />}
            </div>
          );
        })}
    </Section>
  );
}
