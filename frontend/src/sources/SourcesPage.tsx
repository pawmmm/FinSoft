// Sources of one book: its institution accounts (through Plaid), the public data services (blockchain history
// of its wallets, prices) and its wallets' syncing. Each public service opens to the accounts whose transaction
// history comes from it and the assets it prices; keyed services show the last characters of their key.
import { InstitutionAccounts } from "./Banks";
import { WalletSync } from "./WalletSync";
import { useBook } from "../books/BookContext";
import { Empty, Loading, Page, Problem, Section } from "../ui/Layout";
import { Fragment, useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { get } from "../api";
import { localWrite } from "../local-write";

type Key = { required: boolean; configured: boolean; fragment: string | null };
type Connection = {
  id: string;
  name: string;
  kind: "institution" | "blockchain" | "prices";
  key: Key;
  history: { id: string | null; name: string; book: string | null }[];
  prices: { coin: string; ticker: string }[];
};
type Connections = {
  categories: { id: string; name: string; connections: Connection[] }[];
};

const KIND: Record<Connection["kind"], string> = {
  institution: "Accounts",
  blockchain: "Blockchain data",
  prices: "Prices",
};

function KeyCell({ connection }: { connection: Connection }) {
  const client = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const { key } = connection;
  if (!key.required) return <span className="muted">Public</span>;
  const save = async () => {
    setSaving(true);
    setError("");
    try {
      await localWrite(
        `/api/v1/connections/${encodeURIComponent(connection.id)}/key`,
        { key: value },
        "PUT",
      );
      setEditing(false);
      setValue("");
      await client.invalidateQueries({ queryKey: ["connections"] });
    } catch (e) {
      setError(e instanceof Error ? e.message : "The key was not saved.");
    } finally {
      setSaving(false);
    }
  };
  if (editing)
    return (
      <form
        className="key-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (value.trim()) void save();
        }}
      >
        <input
          type="password"
          autoComplete="off"
          aria-label={`${connection.name} API key`}
          placeholder="New API key"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          autoFocus
        />
        <button type="submit" disabled={saving || !value.trim()}>
          Save
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => {
            setEditing(false);
            setValue("");
            setError("");
          }}
        >
          Cancel
        </button>
        {error && (
          <span className="edit-error" role="alert">
            {error}
          </span>
        )}
      </form>
    );
  return (
    <span className="key-cell">
      <code>{key.fragment ?? (key.configured ? "Set" : "Not set")}</code>
      <button
        type="button"
        className="link-button"
        aria-label={`Edit ${connection.name} API key`}
        onClick={() => setEditing(true)}
      >
        Edit
      </button>
    </span>
  );
}

function Details({ connection }: { connection: Connection }) {
  return (
    <div className="connection-detail">
      <section>
        <h3>
          Transaction history{" "}
          <span className="count">{connection.history.length}</span>
        </h3>
        {connection.history.length ? (
          <ul className="connection-accounts">
            {connection.history.map((a) => (
              <li key={a.id ?? a.name}>
                {a.id && a.book ? (
                  <Link
                    to={`/b/${encodeURIComponent(a.book)}/accounts/${encodeURIComponent(a.id)}`}
                  >
                    {a.name}
                  </Link>
                ) : (
                  <span>{a.name}</span>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No accounts</p>
        )}
      </section>
      <section>
        <h3>
          Prices <span className="count">{connection.prices.length}</span>
        </h3>
        {connection.prices.length ? (
          <ul className="connection-assets">
            {connection.prices.map((p) => (
              <li key={p.coin} title={p.coin !== p.ticker ? p.coin : undefined}>
                {p.ticker}
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No assets</p>
        )}
      </section>
    </div>
  );
}

function Category({
  name,
  connections,
}: {
  name: string;
  connections: Connection[];
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (id: string) =>
    setOpen((o) => {
      const next = new Set(o);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  return (
    <Section title={name} count={connections.length} flush>
      {connections.length ? (
        <div className="table-scroll">
          <table className="sources-table providers-table">
            <thead>
              <tr>
                <th>Connection</th>
                <th>Type</th>
                <th className="num">Accounts</th>
                <th className="num">Assets</th>
                <th>API key</th>
              </tr>
            </thead>
            {connections.map((c) => {
              const isOpen = open.has(c.id);
              return (
                <tbody key={c.id} className={isOpen ? "open" : ""}>
                  <tr className="provider-row">
                    <td>
                      <button
                        className="provider-toggle"
                        aria-expanded={isOpen}
                        onClick={() => toggle(c.id)}
                      >
                        <span className="caret" />
                        {c.name}
                      </button>
                    </td>
                    <td>{KIND[c.kind]}</td>
                    <td className="num">{c.history.length || "—"}</td>
                    <td className="num">{c.prices.length || "—"}</td>
                    <td>
                      <KeyCell connection={c} />
                    </td>
                  </tr>
                  {isOpen && (
                    <tr className="provider-accounts">
                      <td colSpan={5}>
                        <Details connection={c} />
                      </td>
                    </tr>
                  )}
                </tbody>
              );
            })}
          </table>
        </div>
      ) : (
        <Empty>Nothing connected yet.</Empty>
      )}
    </Section>
  );
}

export function SourcesPage() {
  const { book = "personal" } = useParams();
  const bookName = useBook().book?.name;
  const query = useQuery({
    queryKey: ["connections", book],
    queryFn: () => get<Connections>(`/connections?book=${encodeURIComponent(book)}`),
  });
  useEffect(() => {
    document.title = "Sources · FinSoft";
  }, []);
  return (
    <Page eyebrow={bookName} title="Sources">
      {query.isPending ? (
        <Loading text="Loading sources…" />
      ) : query.isError ? (
        <Problem title="Unable to load sources" message={query.error.message} />
      ) : (
        <>
          <InstitutionAccounts book={book} />
          {query.data.categories.map((c) => (
            <Fragment key={c.id}>
              <Category name={c.name} connections={c.connections} />
            </Fragment>
          ))}
          <WalletSync book={book} />
        </>
      )}
    </Page>
  );
}
