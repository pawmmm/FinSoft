// A book's income and expenses by category for one year (or all years). Top-level categories open to
// their sub-categories. Same rules as Home's income vs. expenses: transfers are left out, refunds
// reduce spending. Gains on disposals (Capital gains by term), crypto income and fees are included; the
// accounts FinSoft posts to itself are renamed like any category (only the Capital gains heading is fixed).
import { Fragment, useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { get, money } from "../api";
import { useBook } from "../books/BookContext";
import { EditText } from "../edit/EditText";
import { localWrite } from "../local-write";
import { Empty, Figure, Loading, Page, Problem, Section } from "../ui/Layout";

type Row = {
  category: string;
  id: string | null;
  amount: string;
  share: string | null;
  own: string | null;
  fixed?: boolean;
  system?: boolean;
  catch_all?: boolean;
  subcategories: {
    category: string;
    id: string;
    name: string;
    amount: string;
    fixed?: boolean;
    system?: boolean;
    catch_all?: boolean;
  }[];
};
type Side = { total: string; rows: Row[] };
export type BookCategories = {
  book: string;
  year: string | null;
  years: string[];
  income: Side;
  expenses: Side;
  net: string;
};

const negative = (v: string) => (v.startsWith("-") ? "negative" : "");


function CategoryTable({
  title,
  side,
  label,
}: {
  title: string;
  side: Side;
  label: string;
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (c: string) =>
    setOpen((o) => {
      const next = new Set(o);
      if (next.has(c)) next.delete(c);
      else next.add(c);
      return next;
    });
  return (
    <Section
      title={title}
      count={side.rows.length}
      flush
      meta={
        <>
          {label} <strong className={`card-figure ${negative(side.total)}`}>{money(side.total)}</strong>
        </>
      }
    >
      {side.rows.length === 0 ? (
        <Empty>No {title.toLowerCase()} in this period.</Empty>
      ) : (
        <div className="table-scroll">
          <table className="data-table categories-table">
            <thead>
              <tr>
                <th>Category</th>
                <th className="num">Amount</th>
                <th className="num">Share</th>
              </tr>
            </thead>
            <tbody>
              {side.rows.map((r) => (
                <Fragment key={r.category}>
                  <tr className={open.has(r.category) ? "has-chains" : ""}>
                    <td>
                      {r.subcategories.length ? (
                        <button
                          className="chain-toggle"
                          aria-expanded={open.has(r.category)}
                          onClick={() => toggle(r.category)}
                        >
                          <span className="caret" />
                          {r.category}
                          <span className="muted small">
                            {" "}
                            · {r.subcategories.length}
                          </span>
                        </button>
                      ) : r.id && !r.fixed ? (
                        <>
                          <EditText
                            value={r.category}
                            label="Category name"
                            required
                            maxLength={80}
                            onSave={(n) => localWrite(`/api/v1/ledger/accounts/${encodeURIComponent(r.id ?? "")}/name`, { name: n })}
                          />
                        </>
                      ) : (
                        r.category
                      )}
                    </td>
                    <td className="num">
                      <span className={negative(r.amount)}>
                        {money(r.amount)}
                      </span>
                    </td>
                    <td className="num">
                      {r.share == null ? "—" : `${r.share}%`}
                    </td>
                  </tr>
                  {open.has(r.category) && (
                    <>
                      {r.own != null && (
                        <tr className="chain-row">
                          <td className="muted">Other</td>
                          <td className={`num ${negative(r.own)}`}>
                            {money(r.own)}
                          </td>
                          <td />
                        </tr>
                      )}
                      {r.subcategories.map((s) => (
                        <tr key={s.category} className="chain-row">
                          <td>
                            {s.fixed ? (
                              s.name
                            ) : (
                              <>
                                <EditText
                                  value={s.name}
                                  label="Category name"
                                  required
                                  maxLength={80}
                                  onSave={(n) => localWrite(`/api/v1/ledger/accounts/${encodeURIComponent(s.id)}/name`, { name: n })}
                                />
                              </>
                            )}
                          </td>
                          <td className={`num ${negative(s.amount)}`}>
                            {money(s.amount)}
                          </td>
                          <td />
                        </tr>
                      ))}
                    </>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

export function CategoriesPage() {
  const { id, book, books } = useBook();
  const [params, setParams] = useSearchParams();
  const year = params.get("year") ?? String(new Date().getFullYear());
  const q = useQuery({
    queryKey: ["books", id, "categories", year],
    queryFn: () =>
      get<BookCategories>(
        `/books/${encodeURIComponent(id)}/categories${year === "all" ? "" : `?year=${year}`}`,
      ),
  });
  useEffect(() => {
    document.title = `Categories · ${book?.name ?? id} · FinSoft`;
  }, [book?.name, id]);
  if (books.data && !book) return <Problem title="Books not found" message={`There are no books named “${id}”.`} />;
  const years = q.data?.years ?? [];
  return (
    <Page
      eyebrow={book?.name ?? id}
      title="Categories"
      meta={
        <>
          Income and expenses{" "}
          {year === "all" ? (years.length ? `from ${years[years.length - 1]} to ${years[0]}` : "in all years") : `in ${year}`}
        </>
      }
      aside={
        <>
          <label className="field-inline">
            <span>Year</span>
            <select
              aria-label="Year"
              value={year}
              onChange={(e) => {
                const p = new URLSearchParams(params);
                p.set("year", e.target.value);
                setParams(p);
              }}
            >
              {!years.includes(year) && year !== "all" && <option value={year}>{year}</option>}
              {years.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
              <option value="all">All years</option>
            </select>
          </label>
          {q.data && <Figure label="Net" value={<span className={negative(q.data.net)}>{money(q.data.net)}</span>} />}
        </>
      }
    >
      {q.isLoading ? (
        <Loading text="Loading categories…" />
      ) : q.error ? (
        <Problem title="Unable to load categories" message={q.error.message} />
      ) : (
        <div className="categories-grid">
          <CategoryTable title="Income" side={q.data!.income} label="Total" />
          <CategoryTable title="Expenses" side={q.data!.expenses} label="Total" />
        </div>
      )}
    </Page>
  );
}
