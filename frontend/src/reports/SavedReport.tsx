// Saved reports: a report the user makes from a title and the income and expense categories it adds up (a top-level
// category with all its sub-categories, or single sub-categories). It reads like income vs. expenses kept to those
// categories, with the same periods and drill-down (payees, then transactions). Definitions are ledger data
// (setting saved_reports), changed through the API and kept in the audit log.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { get, money } from "../api";
import { bookPath } from "../books/BookContext";
import { localWrite } from "../local-write";
import { Figure, Loading, Problem } from "../ui/Layout";
import { type SavedReportDefinition, type Side, useSavedReport } from "./api";
import { fromCents, share, times, toCents } from "./cents";
import { CategoryRows } from "./IncomeExpenseReport";
import { type Include, negative, PeriodPicker, periodText, ReportPage } from "./parts";
import { usePeriod } from "./period";

type Choice = { category: string; id: string | null; subcategories: { category: string; id: string; name: string }[] };
type Choices = { income: { rows: Choice[] }; expenses: { rows: Choice[] } };

const byName = <T extends { category: string }>(rows: T[]) => [...rows].sort((a, b) => a.category.localeCompare(b.category));

/** Make or change a saved report: its title and categories */
export function ReportEditor({ book, report, onDone }: { book: string; report?: SavedReportDefinition; onDone: (id: string | null) => void }) {
  const client = useQueryClient();
  const choices = useQuery({
    queryKey: ["books", book, "categories", "all"],
    queryFn: () => get<Choices>(`/books/${encodeURIComponent(book)}/categories`),
  });
  const [title, setTitle] = useState(report?.title ?? "");
  const [chosen, setChosen] = useState<string[]>(report?.categories ?? []);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pick = (id: string, on: boolean) => setChosen((c) => (on ? (c.includes(id) ? c : [...c, id]) : c.filter((x) => x !== id)));
  const save = async () => {
    setBusy(true);
    setError("");
    try {
      const body = { title, categories: chosen };
      const base = `/api/v1/books/${encodeURIComponent(book)}/saved-reports`;
      const saved = report
        ? await localWrite<SavedReportDefinition>(`${base}/${encodeURIComponent(report.id)}`, body, "PUT")
        : await localWrite<SavedReportDefinition>(base, body);
      await client.invalidateQueries({ queryKey: ["books", book, "saved-reports"] });
      onDone(saved.id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const wanted = filter.trim().toLowerCase();
  const sides = useMemo(
    () =>
      (["expenses", "income"] as const).map((side) => ({
        side,
        rows: byName(choices.data?.[side].rows ?? []).filter(
          (r) => !wanted || r.category.toLowerCase().includes(wanted) || r.subcategories.some((s) => s.category.toLowerCase().includes(wanted)),
        ),
      })),
    [choices.data, wanted],
  );
  return (
    <section className="report-editor" aria-label={report ? "Change report" : "New report"}>
      <div className="report-editor-head">
        <label className="field-inline">
          <span>Title</span>
          <input value={title} maxLength={80} autoFocus onChange={(e) => setTitle(e.target.value)} disabled={busy} />
        </label>
        <label className="field-inline">
          <span>Find</span>
          <input type="search" value={filter} placeholder="Category" onChange={(e) => setFilter(e.target.value)} />
        </label>
        <span className="muted small">{chosen.length} chosen · a category brings its sub-categories</span>
      </div>
      {choices.isLoading ? (
        <Loading text="Loading categories…" />
      ) : choices.error ? (
        <Problem title="Unable to load categories" message={choices.error.message} />
      ) : (
        <div className="report-editor-sides">
          {sides.map(({ side, rows }) => (
            <fieldset key={side}>
              <legend>{side === "expenses" ? "Expenses" : "Income"}</legend>
              <ul>
                {rows.map((r) => {
                  const whole = r.id != null && chosen.includes(r.id);
                  return (
                    <li key={r.category}>
                      <label>
                        <input type="checkbox" disabled={busy || r.id == null} checked={whole} onChange={(e) => r.id && pick(r.id, e.target.checked)} />{" "}
                        <strong>{r.category}</strong>
                      </label>
                      {r.subcategories.length > 0 && (
                        <ul>
                          {byName(r.subcategories).map((s) => (
                            <li key={s.id}>
                              <label>
                                <input
                                  type="checkbox"
                                  disabled={busy || whole}
                                  checked={whole || chosen.includes(s.id)}
                                  onChange={(e) => pick(s.id, e.target.checked)}
                                />{" "}
                                {s.name.replaceAll(":", " › ")}
                              </label>
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  );
                })}
              </ul>
            </fieldset>
          ))}
        </div>
      )}
      <div className="home-customize-actions">
        <button className="primary" disabled={busy || !title.trim() || !chosen.length} onClick={save}>
          {report ? "Save" : "Make report"}
        </button>
        <button disabled={busy} onClick={() => onDone(null)}>
          Cancel
        </button>
      </div>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

/** A total spread over the period: per month (calendar months, a part month counting its share of days) and per year */
function Rates({ perMonth, perYear, months }: { perMonth: string | null | undefined; perYear: string | null | undefined; months: string }) {
  if (perMonth == null) return null;
  return (
    <span className="figure-rates" title={`Over ${months} months`}>
      <span>
        <span className={negative(perMonth)}>{money(perMonth)}</span> per month
      </span>
      {perYear != null && (
        <span>
          <span className={negative(perYear)}>{money(perYear)}</span> per year
        </span>
      )}
    </span>
  );
}

/** A simulated entry: a what-if expense given per month, kept only while the page is open */
type Simulation = { key: number; name: string; perMonth: string; on: boolean };

/** The expenses side with the simulated entries that count added: totals, per month and per year, and shares of the
 * new total (exact cents) */
function withSimulations(side: Side, sims: { cents: bigint; months: bigint; year: bigint }[]): Side {
  if (!sims.length) return side;
  const sum = (pick: (s: (typeof sims)[number]) => bigint) => sims.reduce((t, s) => t + pick(s), 0n);
  const total = (toCents(side.total) ?? 0n) + sum((s) => s.cents);
  return {
    ...side,
    total: fromCents(total),
    per_month: fromCents((toCents(side.per_month) ?? 0n) + sum((s) => s.months)),
    per_year: fromCents((toCents(side.per_year) ?? 0n) + sum((s) => s.year)),
    rows: side.rows.map((r) => ({ ...r, share: r.included === false ? null : share(toCents(r.amount) ?? 0n, total) })),
  };
}

/** /b/:book/reports/saved/:saved */
export function SavedReportView({ book, report }: { book: string; report: SavedReportDefinition }) {
  const [period, setPeriod] = usePeriod();
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState("");
  const [sims, setSims] = useState<Simulation[]>([]);
  const navigate = useNavigate();
  const client = useQueryClient();
  // Parts turned off for this view live in the address (?off=…, comma separated): every part starts counted
  const [params, setParams] = useSearchParams();
  const off = useMemo(() => (params.get("off") ?? "").split(",").filter(Boolean).sort(), [params]);
  const include: Include = {
    on: (key) => !off.includes(key),
    toggle: (key) =>
      setParams(
        (p) => {
          const next = new URLSearchParams(p);
          const keys = off.includes(key) ? off.filter((k) => k !== key) : [...off, key];
          if (keys.length) next.set("off", keys.join(","));
          else next.delete("off");
          return next;
        },
        { replace: true },
      ),
  };
  const q = useSavedReport(book, report.id, period.start, period.end, off);
  const remove = async () => {
    if (!window.confirm(`Delete the report “${report.title}”? Its categories and transactions are not changed.`)) return;
    try {
      await localWrite(`/api/v1/books/${encodeURIComponent(book)}/saved-reports/${encodeURIComponent(report.id)}`, null, "DELETE");
      await client.invalidateQueries({ queryKey: ["books", book, "saved-reports"] });
      navigate(bookPath(book, "/reports"));
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const d = q.data;
  // each simulated entry: its amount per month as given, for the period (× the period's months) and per year (× 12)
  const figured = sims.map((s) => {
    const months = toCents(s.perMonth);
    return {
      ...s,
      valid: months != null,
      months: months ?? 0n,
      cents: months != null && d ? times(months, d.months_exact) : 0n,
      year: (months ?? 0n) * 12n,
    };
  });
  const counted = figured.filter((s) => s.on && s.valid);
  const expenses = d ? withSimulations(d.expenses, counted) : undefined;
  const simulated = figured.map((s) => ({
    ...s,
    share: s.on && s.valid && expenses ? share(s.cents, toCents(expenses.total) ?? 0n) : null,
  }));
  const net = d && expenses ? fromCents((toCents(d.income.total) ?? 0n) - (toCents(expenses.total) ?? 0n)) : undefined;
  const netRate = (of: string | null | undefined, ex: string | null | undefined) =>
    of == null || ex == null ? null : fromCents((toCents(of) ?? 0n) - (toCents(ex) ?? 0n));
  const both = d != null && d.income.rows.length > 0 && (d.expenses.rows.length > 0 || counted.length > 0);
  const incomeOnly = d != null && d.income.rows.length > 0 && !both;
  const change = (key: number, patch: Partial<Simulation>) => setSims((all) => all.map((s) => (s.key === key ? { ...s, ...patch } : s)));
  const footer = d && (
    <>
      {simulated.map((s) => (
        <tr key={s.key} className={`sim-row ${s.on && s.valid ? "" : "is-excluded"}`}>
          <td>
            <span className="sim-badge">Simulation</span>
            <input
              className="sim-name"
              aria-label="Simulated entry"
              placeholder="What it is"
              maxLength={80}
              value={s.name}
              onChange={(e) => change(s.key, { name: e.target.value })}
            />
          </td>
          <td className={`num ${negative(fromCents(s.cents))}`}>{s.valid ? money(fromCents(s.cents)) : "—"}</td>
          <td className="num">
            <input
              className={`sim-amount ${s.perMonth && !s.valid ? "is-invalid" : ""}`}
              aria-label={`${s.name || "Simulated entry"} per month`}
              inputMode="decimal"
              placeholder="0.00"
              value={s.perMonth}
              onChange={(e) => change(s.key, { perMonth: e.target.value })}
            />
          </td>
          <td className="num">{s.valid ? money(fromCents(s.year)) : "—"}</td>
          <td className="num">{s.share == null ? "—" : `${s.share}%`}</td>
          <td className="include-cell">
            <input type="checkbox" aria-label={`Include ${s.name || "simulated entry"}`} checked={s.on} onChange={(e) => change(s.key, { on: e.target.checked })} />
            <button className="sim-remove" aria-label={`Remove ${s.name || "simulated entry"}`} title="Remove" onClick={() => setSims((all) => all.filter((x) => x.key !== s.key))}>
              ×
            </button>
          </td>
        </tr>
      ))}
      <tr className="sim-add-row">
        <td colSpan={6}>
          <button
            className="link-button"
            onClick={() => setSims((all) => [...all, { key: (all.at(-1)?.key ?? 0) + 1, name: "", perMonth: "", on: true }])}
          >
            + Add simulated entry
          </button>
          <span className="muted small"> Given per month; kept only while this page is open, never saved to the books.</span>
        </td>
      </tr>
    </>
  );
  return (
    <ReportPage
      title={report.title}
      meta={periodText(period.start, period.end)}
      tools={
        <>
          <PeriodPicker period={period} onChange={setPeriod} />
          <span className="report-toolbar-actions">
            <button onClick={() => setEditing((e) => !e)} aria-expanded={editing}>
              Change report
            </button>
            {off.length > 0 && (
              <button
                onClick={() =>
                  setParams(
                    (p) => {
                      const next = new URLSearchParams(p);
                      next.delete("off");
                      return next;
                    },
                    { replace: true },
                  )
                }
              >
                Include all ({off.length} left out)
              </button>
            )}
            <button className="link-button" onClick={remove}>
              Delete
            </button>
          </span>
        </>
      }
      figures={
        d &&
        expenses &&
        (both ? (
          <>
            <Figure className="small" label="Income" value={money(d.income.total)} />
            <Figure className="small" label={counted.length ? "Expenses with simulations" : "Expenses"} value={money(expenses.total)} />
            <Figure
              className="small"
              label="Net"
              value={<span className={negative(net)}>{money(net)}</span>}
              note={
                <Rates
                  perMonth={netRate(d.income.per_month, expenses.per_month)}
                  perYear={netRate(d.income.per_year, expenses.per_year)}
                  months={d.months}
                />
              }
            />
          </>
        ) : incomeOnly ? (
          <Figure label="Total" value={money(d.income.total)} note={<Rates perMonth={d.income.per_month} perYear={d.income.per_year} months={d.months} />} />
        ) : (
          <Figure
            label={counted.length ? `Total with ${counted.length} simulated` : "Total"}
            value={money(expenses.total)}
            note={<Rates perMonth={expenses.per_month} perYear={expenses.per_year} months={d.months} />}
          />
        ))
      }
    >
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      {editing && <ReportEditor book={book} report={report} onDone={() => setEditing(false)} />}
      {d && (
        <p className="muted small report-categories">
          Categories: {d.categories.map((c) => c.category.replaceAll(":", " › ")).join(" · ")}
        </p>
      )}
      {q.isLoading ? (
        <Loading text="Loading the report…" />
      ) : q.error ? (
        <Problem title="Unable to load this report" message={q.error.message} />
      ) : (
        <div className={`report-column ${q.isPlaceholderData ? "is-stale" : ""}`}>
          {!incomeOnly && (
            <CategoryRows
              book={book}
              title="Expenses"
              side={expenses!}
              start={period.start}
              end={period.end}
              include={include}
              monthly
              footer={footer}
              extra={sims.length}
            />
          )}
          {d!.income.rows.length > 0 && (
            <CategoryRows book={book} title="Income" side={d!.income} start={period.start} end={period.end} include={include} monthly />
          )}
        </div>
      )}
    </ReportPage>
  );
}
