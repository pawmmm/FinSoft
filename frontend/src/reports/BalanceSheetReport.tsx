// Balance sheet on a day (today, the end of last year, or a chosen day) at book value, laid out like an accountant's:
// Assets (Current Assets → Bank Accounts, Accounts Receivable, Other Current Assets; Fixed Assets; Other Assets), then
// Liabilities and Equity, with Retained Earnings and this fiscal year's Net Income under Equity.
import { useSearchParams } from "react-router";
import { date, money } from "../api";
import { Figure, Loading, Problem } from "../ui/Layout";
import { type BalanceSheet, type SheetNode, useBalanceSheet } from "./api";
import { negative, ReportPage } from "./parts";
import { today } from "./period";
import { accountLines, type Line, Statement } from "./Statement";

const DAY = /^\d{4}-\d{2}-\d{2}$/;
const CHOICES = [
  { id: "today", label: "Today" },
  { id: "last-year", label: "End of last year" },
  { id: "custom", label: "Custom date" },
] as const;
type Choice = (typeof CHOICES)[number]["id"];

function useAsOf(): [Choice, string, (choice: Choice, day?: string) => void] {
  const [params, setParams] = useSearchParams();
  const raw = params.get("as");
  const choice: Choice = CHOICES.some((c) => c.id === raw) ? (raw as Choice) : "today";
  const now = today();
  const day =
    choice === "last-year"
      ? `${Number(now.slice(0, 4)) - 1}-12-31`
      : choice === "custom" && DAY.test(params.get("date") ?? "")
        ? params.get("date")!
        : now;
  const set = (next: Choice, nextDay?: string) => {
    const p = new URLSearchParams(params);
    p.set("as", next);
    if (next === "custom") p.set("date", nextDay ?? day);
    else p.delete("date");
    setParams(p, { replace: true });
  };
  return [choice, day, set];
}

/** A heading, what is under it, and its total; the top level is a shaded band */
function nodeLines(n: SheetNode, depth: number): Line[] {
  const out: Line[] = [depth === 0 ? { kind: "band", key: n.id, label: n.name } : { kind: "heading", key: n.id, label: n.name, depth }];
  for (const c of n.children ?? []) out.push(...nodeLines(c, depth + 1));
  for (const r of n.accounts ?? []) out.push(...accountLines(r, depth + 1, n.id));
  out.push({ kind: "total", key: `${n.id}/total`, label: `Total ${n.name}`, amount: n.total, depth });
  return out;
}

export function BalanceSheetReport({ book, bookName }: { book: string; bookName: string }) {
  const [choice, day, setAsOf] = useAsOf();
  const q = useBalanceSheet(book, day);
  const data: BalanceSheet | undefined = q.data;
  return (
    <ReportPage
      title="Balance sheet"
      meta={`As of ${date(day)}, at book value`}
      tools={
        <div className="period-picker">
          <label className="field-inline">
            <span>As of</span>
            <select aria-label="As of" value={choice} onChange={(e) => setAsOf(e.target.value as Choice)}>
              {CHOICES.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label}
                </option>
              ))}
            </select>
          </label>
          {choice === "custom" && (
            <input type="date" aria-label="Date" value={day} onChange={(e) => e.target.value && setAsOf("custom", e.target.value)} />
          )}
        </div>
      }
      figures={
        data && (
          <>
            <Figure className="small" label="Assets" value={money(data.total_assets)} />
            <Figure className="small" label="Liabilities" value={money(data.total_liabilities)} />
            <Figure className="small" label="Equity" value={<span className={negative(data.total_equity)}>{money(data.total_equity)}</span>} />
          </>
        )
      }
    >
      {q.isLoading ? (
        <Loading text="Loading the balance sheet…" />
      ) : q.error ? (
        <Problem title="Unable to load the balance sheet" message={q.error.message} />
      ) : (
        <div className={q.isPlaceholderData ? "is-stale" : ""}>
          {!data!.balanced && (
            <Problem title="The balance sheet does not balance" message="Assets do not equal liabilities and equity." />
          )}
          <Statement
            book={book}
            company={bookName}
            title="Balance Sheet"
            when={`As of ${date(data!.date)}`}
            column="Total"
            lines={data!.tree.flatMap((n) => nodeLines(n, 0))}
          />
        </div>
      )}
    </ReportPage>
  );
}
