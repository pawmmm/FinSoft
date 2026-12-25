// Payees (docs/payees.md): who this book paid or was paid by, named one way — the company that bills the charge — with
// the bank wording each one is recognised by (aliases). Rename one, merge two names of the same company, add or remove
// wording; and name the bank wording no payee is known for yet. Figures never change: only names and recognition.
import { useDeferredValue, useEffect, useId, useState } from "react";
import { useParams } from "react-router";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { date, get } from "../api";
import { useBook } from "../books/BookContext";
import { localWrite } from "../local-write";
import { EditText } from "../edit/EditText";
import { Empty, Loading, Page, Problem, Section } from "../ui/Layout";

type Alias = { id: string; kind: "text" | "merchant"; pattern: string; memo: string | null; origin: string };
type Payee = { id: string; name: string; entries: number; aliases: Alias[] };
type Group = {
  pattern: string | null;
  wording: string;
  merchant_name: string | null;
  institution: string | null;
  suggested_name: string | null;
  processor: string | null;
  count: number;
  asked: number;
  last_date: string;
};

const SHOWN = 200;

const payeesPath = (book: string, q: string, limit: number) =>
  `/payees?book=${encodeURIComponent(book)}&limit=${limit}${q ? `&q=${encodeURIComponent(q)}` : ""}`;

/** Payee names matching what is typed (searched on the server: a book can have thousands), for a datalist. */
function usePayeeNames(book: string, text: string) {
  const q = useDeferredValue(text.trim());
  const found = useQuery({
    queryKey: ["payees", book, "names", q],
    queryFn: () => get<{ payees: Payee[] }>(payeesPath(book, q, 20)),
    enabled: q.length >= 2,
    placeholderData: keepPreviousData,
  });
  return found.data?.payees ?? [];
}

function AliasChips({ p, book, act }: { p: Payee; book: string; act: Act }) {
  const [adding, setAdding] = useState("");
  return (
    <div className="payee-aliases">
      {p.aliases.map((a) => (
        <span key={a.id} className="chip" title={a.kind === "merchant" ? "Plaid merchant id" : `Bank wording containing “${a.pattern}”`}>
          {a.kind === "merchant" ? "Plaid merchant" : a.pattern}
          {a.memo ? ` → ${a.memo}` : ""}
          <button
            type="button"
            className="chip-remove"
            aria-label={`Remove ${a.pattern} from ${p.name}`}
            onClick={() => void act(() => localWrite(`/api/v1/payees/aliases/${a.id}/remove`, { book }))}
          >
            ×
          </button>
        </span>
      ))}
      <form
        className="chip-add"
        onSubmit={(e) => {
          e.preventDefault();
          if (!adding.trim()) return;
          void act(async () => {
            await localWrite(`/api/v1/payees/${p.id}/aliases`, { book, pattern: adding.trim() });
            setAdding("");
          });
        }}
      >
        <input
          value={adding}
          onChange={(e) => setAdding(e.target.value)}
          placeholder="+ wording"
          aria-label={`Bank wording for ${p.name}`}
          maxLength={200}
        />
      </form>
    </div>
  );
}

type Act = (run: () => Promise<unknown>) => Promise<void>;

function MergeInto({ p, book, act }: { p: Payee; book: string; act: Act }) {
  const [open, setOpen] = useState(false);
  const [into, setInto] = useState("");
  const names = usePayeeNames(book, open ? into : "");
  const list = useId();
  if (!open)
    return (
      <button type="button" className="link-button" onClick={() => setOpen(true)} aria-label={`Merge ${p.name} into another payee`}>
        Merge…
      </button>
    );
  return (
    <form
      className="payee-merge"
      onSubmit={(e) => {
        e.preventDefault();
        void act(async () => {
          const name = into.trim().toLowerCase();
          const found = await get<{ payees: Payee[] }>(payeesPath(book, into.trim(), 50));
          const target = found.payees.find((x) => x.name.toLowerCase() === name && x.id !== p.id);
          if (!target) throw new Error(`No other payee is named ${into.trim()}`);
          if (!window.confirm(`Merge ${p.name} into ${target.name}? Its ${p.entries} entries, wording and rules move to ${target.name}.`)) return;
          await localWrite(`/api/v1/payees/${p.id}/merge`, { book, into: target.id });
          setOpen(false);
          setInto("");
        });
      }}
    >
      <input value={into} onChange={(e) => setInto(e.target.value)} list={list} required autoFocus maxLength={120}
             placeholder="Merge into…" aria-label={`Merge ${p.name} into`} />
      <datalist id={list}>
        {names.filter((x) => x.id !== p.id).map((x) => (
          <option key={x.id} value={x.name} />
        ))}
      </datalist>
      <button type="submit" className="link-button">Merge</button>
      <button type="button" className="link-button" onClick={() => setOpen(false)}>Cancel</button>
    </form>
  );
}

function NameIt({ g, book, act }: { g: Group; book: string; act: Act }) {
  const [name, setName] = useState(g.suggested_name ?? "");
  const [pattern, setPattern] = useState(g.pattern ?? "");
  const names = usePayeeNames(book, name);
  const list = useId();
  const known = names.find((p) => p.name.toLowerCase() === name.trim().toLowerCase());
  return (
    <form
      className="payee-name-it"
      onSubmit={(e) => {
        e.preventDefault();
        void act(async () => {
          const payee = known ?? (await localWrite<Payee>("/api/v1/payees", { book, name: name.trim() }));   // an existing name is reused
          await localWrite(`/api/v1/payees/${payee.id}/aliases`, { book, pattern: pattern.trim() });
        });
      }}
    >
      <datalist id={list}>
        {names.map((p) => (
          <option key={p.id} value={p.name} />
        ))}
      </datalist>
      <input value={name} onChange={(e) => setName(e.target.value)} list={list} required maxLength={120} aria-label={`Payee for ${g.wording}`} />
      <input value={pattern} onChange={(e) => setPattern(e.target.value)} required maxLength={200} aria-label={`Wording for ${g.wording}`} />
      <button type="submit" className="primary-button">
        {known ? "Add to payee" : "New payee"}
      </button>
    </form>
  );
}

export function PayeesPage() {
  const client = useQueryClient();
  const { book = "personal" } = useParams();
  const bookInfo = useBook().book;
  const [filter, setFilter] = useState("");
  const q = useDeferredValue(filter.trim());
  const list = useQuery({
    queryKey: ["payees", book, "list", q],
    queryFn: () => get<{ payees: Payee[]; total: number }>(payeesPath(book, q, SHOWN)),   // searched on the server
    placeholderData: keepPreviousData,
  });
  const open = useQuery({ queryKey: ["payees", "unresolved", book], queryFn: () => get<{ groups: Group[]; total: number }>(`/payees/unresolved?book=${encodeURIComponent(book)}`) });
  const [error, setError] = useState("");
  useEffect(() => {
    document.title = "Payees · FinSoft";
  }, []);
  const act: Act = async (run) => {
    setError("");
    try {
      await run();
      await client.invalidateQueries({ queryKey: ["payees"] });
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const shown = list.data?.payees ?? [];
  if (list.isPending) return <Loading />;
  if (list.isError) return <Problem message={list.error.message} />;
  return (
    <Page eyebrow={bookInfo?.name ?? book} title="Payees" className="payees-page">
      {error && (
        <p className="edit-error page-error" role="alert">
          {error}
        </p>
      )}
      <Section
        title="Bank wording without a payee"
        count={open.data?.total}
        meta="Name the company each one is. The wording is remembered for that payee: its charges come in under that name from now on (past entries are named in the history clean-up)."
        flush
      >
        {open.isPending ? (
          <Loading />
        ) : !open.data?.groups.length ? (
          <Empty>Every bank wording in this book has a payee.</Empty>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Bank wording</th>
                  <th className="num">Times</th>
                  <th>Last</th>
                  <th>Payee · wording to remember</th>
                </tr>
              </thead>
              <tbody>
                {open.data.groups.map((g) => (
                  <tr key={`${g.pattern}|${g.wording}`}>
                    <td>
                      <span className="q-description">{g.wording}</span>
                      {g.merchant_name && <small className="muted"> · Plaid: {g.merchant_name}</small>}
                      {g.processor && <small className="muted"> · through {g.processor}</small>}
                    </td>
                    <td className="num">{g.count}</td>
                    <td>{date(g.last_date)}</td>
                    <td>
                      <NameIt g={g} book={book} act={act} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section
        title="Payees"
        count={list.data.total}
        meta="The company that bills the charge, one name each; what was bought goes in the memo. Rename one, add the bank wording it is recognised by, or merge two names of the same company."
        tools={
          <input
            type="search"
            placeholder="Find a payee or wording"
            aria-label="Find a payee or wording"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        }
        flush
      >
        {shown.length === 0 ? (
          <Empty>{q ? "No payee matches." : "No payees yet."}</Empty>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Payee</th>
                  <th className="num">Entries</th>
                  <th>Recognised by</th>
                  <th aria-label="Merge" />
                </tr>
              </thead>
              <tbody>
                {shown.map((p) => (
                  <tr key={p.id}>
                    <td>
                      <EditText
                        value={p.name}
                        label={`Rename ${p.name}`}
                        maxLength={120}
                        onSave={async (name) => {
                          await localWrite(`/api/v1/payees/${p.id}`, { book, name }, "PUT");   // a refusal shows on the field
                          await client.invalidateQueries({ queryKey: ["payees"] });
                        }}
                      />
                    </td>
                    <td className="num">{p.entries}</td>
                    <td>
                      <AliasChips p={p} book={book} act={act} />
                    </td>
                    <td>
                      <MergeInto p={p} book={book} act={act} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {list.data.total > shown.length && (
              <p className="form-help">
                Showing {shown.length} of {list.data.total}, most used first: find a payee by name or wording to see the rest.
              </p>
            )}
          </div>
        )}
      </Section>
    </Page>
  );
}
