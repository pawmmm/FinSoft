import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { date, get, money } from "../api";
import { useAccountTree } from "../books/api";
import { useBook } from "../books/BookContext";
import { localWrite } from "../local-write";
import { Figure, Page, Problem } from "../ui/Layout";
import { defaultWidgets, HOME_WIDGETS } from "./widgets";

/** The book's Home sections: its own choice, else the default for its kind */
function useHome(book: string) {
  return useQuery({
    queryKey: ["books", book, "home"],
    queryFn: () => get<{ widgets: string[] | null }>(`/books/${encodeURIComponent(book)}/home`),
  });
}

function Customize({ book, kind, shown, own, onClose }: { book: string; kind: string; shown: string[]; own: boolean; onClose: () => void }) {
  const client = useQueryClient();
  const [chosen, setChosen] = useState<string[]>(shown);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async (widgets: string[] | null) => {
    setBusy(true);
    setError("");
    try {
      await localWrite(`/api/v1/books/${encodeURIComponent(book)}/home`, { widgets }, "PUT");
      await client.invalidateQueries({ queryKey: ["books", book, "home"] });
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="home-customize" aria-label="Home sections">
      <p className="muted">Sections on this book&apos;s Home page:</p>
      <ul>
        {HOME_WIDGETS.map((w) => (
          <li key={w.id}>
            <label>
              <input
                type="checkbox"
                checked={chosen.includes(w.id)}
                disabled={busy}
                onChange={(e) =>
                  setChosen(e.target.checked ? HOME_WIDGETS.map((x) => x.id).filter((id) => id === w.id || chosen.includes(id)) : chosen.filter((id) => id !== w.id))
                }
              />{" "}
              {w.title}
            </label>
          </li>
        ))}
      </ul>
      <div className="home-customize-actions">
        <button className="primary" disabled={busy} onClick={() => save(chosen)}>
          Save
        </button>
        <button disabled={busy} onClick={onClose}>
          Cancel
        </button>
        {own && (
          <button className="link-button" disabled={busy} onClick={() => save(null)}>
            Back to the default ({defaultWidgets(kind).length} sections)
          </button>
        )}
      </div>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

export function HomePage() {
  const { id, book, books } = useBook();
  const tree = useAccountTree(id);
  const home = useHome(id);
  const [customizing, setCustomizing] = useState(false);
  useEffect(() => {
    document.title = `${book?.name ?? "Home"} · FinSoft`;
  }, [book?.name]);
  useEffect(() => setCustomizing(false), [id]);
  if (books.data && !book) return <Problem title="Books not found" message={`There are no books named “${id}”.`} />;
  const kind = book?.kind ?? "personal";
  const own = home.data?.widgets ?? null;
  const shown = own ?? defaultWidgets(kind);
  return (
    <Page
      eyebrow={kind === "personal" ? "Personal books" : "Company books"}
      title={book?.name ?? id}
      meta={
        <>
          {tree.data ? <>Values on {date(tree.data.as_of)} · </> : null}
          <button className="link-button" aria-expanded={customizing} onClick={() => setCustomizing(!customizing)}>
            Customize
          </button>
        </>
      }
      aside={tree.data && <Figure label="Net worth" value={money(tree.data.net_worth, 0)} />}
    >
      {customizing && home.data && (
        <Customize book={id} kind={kind} shown={shown} own={own !== null} onClose={() => setCustomizing(false)} />
      )}
      {home.data && (
        <div className="widget-grid">
          {HOME_WIDGETS.filter((w) => shown.includes(w.id)).map((w) => (
            <div key={w.id} className={`widget-cell ${w.span}`}>
              <w.component book={id} />
            </div>
          ))}
        </div>
      )}
    </Page>
  );
}
