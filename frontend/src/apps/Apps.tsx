// AI agents and other MCP clients connected to FinSoft. The approval page (/connect/<request>) is where a client
// lands after asking to connect: the owner sees who is asking and for what, chooses the books and permissions, and
// approves or denies. Connected apps (/apps) lists what is connected, with Revoke, and makes personal tokens for
// agents that cannot sign in through the browser.
import { Fragment, useState } from "react";
import { useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { date, get } from "../api";
import { localWrite } from "../local-write";
import { Empty, Loading, Page, Problem, Section } from "../ui/Layout";

type Scope = { scope: string; allows: string };
type BookRow = { id: string; name: string; kind: string };
type App = {
  id: string;
  kind: "oauth" | "personal";
  name: string;
  approved_by: string;
  scopes: string[];
  books: string[];
  approved_at: string;
  last_used_at: string | null;
  last_tool: string | null;
  redirect: string[] | null;
};
type Info = { url: string; scopes: Scope[]; books: BookRow[]; apps: App[] };
type Request = { id: string; client: string; redirect: string; requested: string[]; scopes: Scope[]; books: BookRow[] };

function hostOf(url: string) {
  try {
    const u = new URL(url);
    return u.host;
  } catch {
    return url;
  }
}

function Choices({
  scopes,
  books,
  chosenScopes,
  chosenBooks,
  setScopes,
  setBooks,
  disabled,
}: {
  scopes: Scope[];
  books: BookRow[];
  chosenScopes: string[];
  chosenBooks: string[];
  setScopes: (v: string[]) => void;
  setBooks: (v: string[]) => void;
  disabled: boolean;
}) {
  const toggle = (list: string[], id: string, on: boolean) => (on ? [...list, id] : list.filter((x) => x !== id));
  return (
    <div className="app-choices">
      <fieldset>
        <legend>Books it may use</legend>
        {books.map((b) => (
          <label key={b.id}>
            <input
              type="checkbox"
              checked={chosenBooks.includes(b.id)}
              disabled={disabled}
              onChange={(e) => setBooks(toggle(chosenBooks, b.id, e.target.checked))}
            />{" "}
            {b.name}
          </label>
        ))}
      </fieldset>
      <fieldset>
        <legend>What it may do</legend>
        {scopes.map((s) => (
          <label key={s.scope}>
            <input
              type="checkbox"
              checked={chosenScopes.includes(s.scope)}
              disabled={disabled}
              onChange={(e) => setScopes(toggle(chosenScopes, s.scope, e.target.checked))}
            />{" "}
            {s.allows}
          </label>
        ))}
      </fieldset>
    </div>
  );
}

export function ConnectPage() {
  const { requestId = "" } = useParams();
  const q = useQuery({
    queryKey: ["mcp", "request", requestId],
    queryFn: () => get<Request>(`/mcp/requests/${encodeURIComponent(requestId)}`),
    retry: false,
  });
  const [scopes, setScopes] = useState<string[] | null>(null);
  const [books, setBooks] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState<string | null>(null);
  if (q.isPending) return <Loading />;
  if (q.isError) return <Problem title="This connection request is no longer open" message={q.error.message} />;
  const r = q.data;
  const chosen = scopes ?? r.requested;
  const answer = async (approve: boolean) => {
    setBusy(true);
    setError("");
    try {
      const result = await localWrite<{ redirect: string }>(
        `/api/v1/mcp/requests/${encodeURIComponent(r.id)}/${approve ? "approve" : "deny"}`,
        approve ? { scopes: chosen, books } : {},
      );
      setDone(approve ? "Approved. You can close this tab and return to the agent." : "Denied. The agent was told no.");
      window.location.assign(result.redirect);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  return (
    <Page eyebrow="Connect an app" title={`${r.client} wants to connect to FinSoft`} meta={`It will return to ${hostOf(r.redirect)}`}>
      <Section title="Choose what it may use">
        {done ? (
          <p>{done}</p>
        ) : (
          <>
            <Choices
              scopes={r.scopes}
              books={r.books}
              chosenScopes={chosen}
              chosenBooks={books}
              setScopes={setScopes}
              setBooks={setBooks}
              disabled={busy}
            />
            <p className="muted">
              It can only do what is ticked, in the books ticked. What it sends is checked by FinSoft before anything reaches your books.
              You can change or revoke it any time on Apps.
            </p>
            <div className="app-actions">
              <button className="primary" disabled={busy || books.length === 0} onClick={() => void answer(true)}>
                Approve
              </button>
              <button disabled={busy} onClick={() => void answer(false)}>
                Deny
              </button>
              {books.length === 0 && <span className="muted">Choose at least one book.</span>}
            </div>
            {error && (
              <p className="edit-error" role="alert">
                {error}
              </p>
            )}
          </>
        )}
      </Section>
    </Page>
  );
}

function NewToken({ info, onClose }: { info: Info; onClose: () => void }) {
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>([]);
  const [books, setBooks] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [token, setToken] = useState<string | null>(null);
  if (token)
    return (
      <div className="app-token">
        <p>
          Copy this token now; FinSoft will not show it again. Give it to the agent as <code>Authorization: Bearer …</code>.
        </p>
        <code className="app-token-value">{token}</code>
        <div className="app-actions">
          <button onClick={() => void navigator.clipboard?.writeText(token)}>Copy</button>
          <button className="primary" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    );
  return (
    <form
      className="app-token"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          const made = await localWrite<{ token: string }>("/api/v1/mcp/tokens", { name: name.trim(), scopes, books });
          setToken(made.token);
          await client.invalidateQueries({ queryKey: ["mcp"] });
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <label>
        Name{" "}
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={60} required placeholder="e.g. Nightly agent" />
      </label>
      <Choices
        scopes={info.scopes}
        books={info.books}
        chosenScopes={scopes}
        chosenBooks={books}
        setScopes={setScopes}
        setBooks={setBooks}
        disabled={busy}
      />
      <div className="app-actions">
        <button className="primary" type="submit" disabled={busy || !name.trim() || !scopes.length || !books.length}>
          Create token
        </button>
        <button type="button" disabled={busy} onClick={onClose}>
          Cancel
        </button>
      </div>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}

function ChangeApp({ app, info, onClose }: { app: App; info: Info; onClose: () => void }) {
  const client = useQueryClient();
  const [scopes, setScopes] = useState<string[]>(app.scopes);
  const [books, setBooks] = useState<string[]>(app.books);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async () => {
    setBusy(true);
    setError("");
    try {
      await localWrite(`/api/v1/mcp/apps/${encodeURIComponent(app.id)}/permissions`, { scopes, books });
      await client.invalidateQueries({ queryKey: ["mcp"] });
      onClose();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  return (
    <div className="app-token">
      <Choices
        scopes={info.scopes}
        books={info.books}
        chosenScopes={scopes}
        chosenBooks={books}
        setScopes={setScopes}
        setBooks={setBooks}
        disabled={busy}
      />
      <p className="muted">Takes effect at once, on the app&apos;s current connection.</p>
      <div className="app-actions">
        <button className="primary" disabled={busy || !scopes.length || !books.length} onClick={() => void save()}>
          Save
        </button>
        <button disabled={busy} onClick={onClose}>
          Cancel
        </button>
      </div>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export function ConnectedAppsPage() {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ["mcp", "info"], queryFn: () => get<Info>("/mcp") });
  const [making, setMaking] = useState(false);
  const [changing, setChanging] = useState<string | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  if (q.isPending) return <Loading />;
  if (q.isError) return <Problem message={q.error.message} />;
  const info = q.data;
  const bookName = (id: string) => info.books.find((b) => b.id === id)?.name ?? id;
  const allows = (s: string) => info.scopes.find((x) => x.scope === s)?.allows ?? s;
  const revoke = async (app: App) => {
    if (!window.confirm(`Revoke ${app.name}? It will stop working at once.`)) return;
    setBusy(app.id);
    setError("");
    try {
      await localWrite(`/api/v1/mcp/apps/${encodeURIComponent(app.id)}/revoke`, {});
      await client.invalidateQueries({ queryKey: ["mcp"] });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  return (
    <Page title="Apps" meta="AI agents and other apps connected to FinSoft through MCP">
      <Section title="Connect an agent">
        <p>
          Add FinSoft to the agent as an MCP server at <code>{info.url}</code>. The agent opens this browser to ask for approval; you choose
          its books and permissions there. For Claude Code:
        </p>
        <pre className="app-command">claude mcp add --transport http finsoft {info.url}</pre>
      </Section>
      <Section
        title="Connected"
        count={info.apps.length}
        tools={
          !making && (
            <button className="link-button" onClick={() => setMaking(true)}>
              Create a personal token
            </button>
          )
        }
        flush={!making}
      >
        {making ? (
          <NewToken info={info} onClose={() => setMaking(false)} />
        ) : info.apps.length === 0 ? (
          <Empty>No apps connected.</Empty>
        ) : (
          <div className="table-scroll">
            <table className="data-table compact">
              <thead>
                <tr>
                  <th>App</th>
                  <th>Books</th>
                  <th>May</th>
                  <th>Approved</th>
                  <th>Last used</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {info.apps.map((a) => (
                <Fragment key={a.id}>
                  <tr>
                    <td>
                      <strong>{a.name}</strong>
                      <small>{a.kind === "personal" ? "Personal token" : a.redirect?.map(hostOf).join(", ")}</small>
                    </td>
                    <td>{a.books.map(bookName).join(", ")}</td>
                    <td>
                      {a.scopes.map((s) => (
                        <div key={s}>{allows(s)}</div>
                      ))}
                    </td>
                    <td>
                      {date(a.approved_at.slice(0, 10))}
                      <small>by {a.approved_by}</small>
                    </td>
                    <td>
                      {a.last_used_at ? date(a.last_used_at.slice(0, 10)) : "Never"}
                      {a.last_tool && <small>{a.last_tool}</small>}
                    </td>
                    <td className="app-row-actions">
                      <button className="link-button" disabled={busy === a.id} onClick={() => setChanging(changing === a.id ? null : a.id)}>
                        Change
                      </button>
                      <button className="link-button" disabled={busy === a.id} onClick={() => void revoke(a)}>
                        Revoke
                      </button>
                    </td>
                  </tr>
                  {changing === a.id && (
                    <tr className="position-marks">
                      <td colSpan={6}>
                        <ChangeApp app={a} info={info} onClose={() => setChanging(null)} />
                      </td>
                    </tr>
                  )}
                </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {error && (
          <p className="edit-error" role="alert">
            {error}
          </p>
        )}
      </Section>
    </Page>
  );
}
