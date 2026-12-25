// Profit and loss for a period, laid out like an accountant's: Income, Cost of Goods Sold, Gross Profit, Expenses, Net
// Operating Income, Other Income and Expenses, Net Other Income, Net Income. Accounts open to their payees (assets, for
// capital gains) and transactions.
import { money } from "../api";
import { Empty, Figure, Loading, Problem } from "../ui/Layout";
import { type ProfitAndLoss, useProfitAndLoss } from "./api";
import { negative, PeriodPicker, periodText, ReportPage } from "./parts";
import { usePeriod } from "./period";
import { accountLines, type Line, Statement } from "./Statement";

function lines(data: ProfitAndLoss): Line[] {
  const out: Line[] = [];
  for (const b of data.blocks) {
    if (b.kind === "subtotal") {
      out.push({ kind: "subtotal", key: b.id, label: b.name, amount: b.amount });
      continue;
    }
    out.push({ kind: "band", key: b.id, label: b.name });
    for (const r of b.rows) out.push(...accountLines(r, 1, b.id));
    out.push({ kind: "total", key: `${b.id}/total`, label: `Total ${b.name}`, amount: b.total, depth: 0 });
  }
  return out;
}

export function ProfitAndLossReport({ book, bookName }: { book: string; bookName: string }) {
  const [period, setPeriod] = usePeriod();
  const q = useProfitAndLoss(book, period.start, period.end);
  const when = periodText(period.start, period.end);
  return (
    <ReportPage
      title="Profit and loss"
      meta={when}
      tools={<PeriodPicker period={period} onChange={setPeriod} />}
      figures={
        q.data && (
          <>
            <Figure className="small" label="Income" value={money(q.data.income)} />
            <Figure className="small" label="Expenses" value={money(q.data.expenses)} />
            <Figure
              className="small"
              label="Net income"
              value={<span className={negative(q.data.net_income)}>{money(q.data.net_income)}</span>}
            />
          </>
        )
      }
    >
      {q.isLoading ? (
        <Loading text="Loading profit and loss…" />
      ) : q.error ? (
        <Problem title="Unable to load profit and loss" message={q.error.message} />
      ) : q.data!.blocks.every((b) => b.kind === "subtotal") ? (
        <Empty>No income or expenses in this period.</Empty>
      ) : (
        <div className={q.isPlaceholderData ? "is-stale" : ""}>
          <Statement
            book={book}
            company={bookName}
            title="Profit and Loss"
            when={when}
            column="Total"
            lines={lines(q.data!)}
            drill={{ start: period.start, end: period.end }}
          />
        </div>
      )}
    </ReportPage>
  );
}
