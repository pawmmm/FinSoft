// Income vs. expenses for a period: income, then expenses, by category, largest first (as on the Categories page, in
// one column). A category opens to its sub-categories (largest first), and a sub-category — or a category without any —
// to its payees (largest first); a payee opens to its transactions (oldest first).
import { Fragment, useEffect, useRef, type ReactNode } from "react";
import { useSearchParams } from "react-router";
import { money } from "../api";
import { Empty, Figure, Loading, Problem, Section } from "../ui/Layout";
import { type Side, useIncomeExpense } from "./api";
import { negative, CategoryChildren, IncludeCell, type Include, RateCell, PeriodPicker, periodText, Toggle, ReportPage, useOpenSet } from "./parts";
import { usePeriod } from "./period";

export function CategoryRows({ book, title, side, start, end, wanted = null, include, monthly = false, footer, extra = 0 }: {
  book: string;
  title: string;
  side: Side;
  start: string;
  end: string;
  /** A category to open and scroll to (from Home's top expenses) */
  wanted?: string | null;
  /** Saved reports: a check box at the end of each row that counts the category in or leaves it out */
  include?: Include;
  /** Saved reports: columns with each category's amount per month and per year */
  monthly?: boolean;
  /** Saved reports: rows after the categories (simulated entries), ``extra`` of them counted in the title */
  footer?: ReactNode;
  extra?: number;
}) {
  const here = wanted != null && side.rows.some((r) => r.category === wanted);
  const [open, toggle] = useOpenSet(here ? [wanted!] : []);
  const anchor = useRef<HTMLTableRowElement>(null);
  useEffect(() => {
    if (here) anchor.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [here]);
  return (
    <Section
      title={title}
      count={side.rows.length + extra}
      flush
      meta={
        <>
          Total <strong className={`card-figure ${negative(side.total)}`}>{money(side.total)}</strong>
          {side.per_month != null && (
            <>
              {" "}
              · <strong className={`card-figure ${negative(side.per_month)}`}>{money(side.per_month)}</strong> per month
            </>
          )}
          {side.per_year != null && (
            <>
              {" "}
              · <strong className={`card-figure ${negative(side.per_year)}`}>{money(side.per_year)}</strong> per year
            </>
          )}
        </>
      }
    >
      {side.rows.length === 0 && !footer ? (
        <Empty>No {title.toLowerCase()} in this period.</Empty>
      ) : (
        <div className="table-scroll">
          <table className="data-table report-table">
            <thead>
              <tr>
                <th>Category</th>
                <th className="num">Amount</th>
                {monthly && (
                  <>
                    <th className="num">Per month</th>
                    <th className="num">Per year</th>
                  </>
                )}
                <th className="num">Share</th>
                {include && <th className="include-cell">Include</th>}
              </tr>
            </thead>
            <tbody>
              {side.rows.map((r) => (
                <Fragment key={r.category}>
                  <tr
                    ref={here && r.category === wanted ? anchor : undefined}
                    className={`${open.has(r.category) ? "is-open" : ""} ${r.category === wanted ? "is-wanted" : ""} ${r.included === false ? "is-excluded" : ""}`}
                  >
                    <td>
                      <Toggle open={open.has(r.category)} onClick={() => toggle(r.category)}>
                        {r.category}
                        {r.subcategories.length > 0 && (
                          <span className="muted small"> · {r.subcategories.map((s) => s.name).join(", ")}</span>
                        )}
                      </Toggle>
                    </td>
                    <td className={`num ${negative(r.amount)}`}>{money(r.amount)}</td>
                    {monthly && (
                      <>
                        <RateCell value={r.per_month} />
                        <RateCell value={r.per_year} />
                      </>
                    )}
                    <td className="num">{r.share == null ? "—" : `${r.share}%`}</td>
                    {include && r.id && <IncludeCell include={include} id={r.id} label={r.category} />}
                    {include && !r.id && <td />}
                  </tr>
                  {open.has(r.category) && (
                    <CategoryChildren
                      book={book}
                      row={r}
                      start={start}
                      end={end}
                      after={1 + (monthly ? 2 : 0) + (include ? 1 : 0)}
                      include={include}
                      monthly={monthly}
                    />
                  )}
                </Fragment>
              ))}
              {footer}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

export function IncomeExpenseReport({ book }: { book: string }) {
  const [period, setPeriod] = usePeriod();
  const wanted = useSearchParams()[0].get("open");
  const q = useIncomeExpense(book, period.start, period.end);
  return (
    <ReportPage
      title="Income vs. expenses"
      meta={periodText(period.start, period.end)}
      tools={<PeriodPicker period={period} onChange={setPeriod} />}
      figures={
        q.data && (
          <>
            <Figure className="small" label="Income" value={money(q.data.income.total)} />
            <Figure className="small" label="Expenses" value={money(q.data.expenses.total)} />
            <Figure className="small" label="Net" value={<span className={negative(q.data.net)}>{money(q.data.net)}</span>} />
          </>
        )
      }
    >
      {q.isLoading ? (
        <Loading text="Loading income and expenses…" />
      ) : q.error ? (
        <Problem title="Unable to load income and expenses" message={q.error.message} />
      ) : (
        <div className={`report-column ${q.isPlaceholderData ? "is-stale" : ""}`}>
          <CategoryRows book={book} title="Income" side={q.data!.income} start={period.start} end={period.end} wanted={wanted} />
          <CategoryRows book={book} title="Expenses" side={q.data!.expenses} start={period.start} end={period.end} wanted={wanted} />
        </div>
      )}
    </ReportPage>
  );
}
