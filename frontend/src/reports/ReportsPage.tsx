// The Reports page: a tile for each report the book has, with a glimpse of its figures. Every book has income vs.
// expenses; company books also have the profit and loss statement and the balance sheet.
import { useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { money } from "../api";
import { bookPath, useBook } from "../books/BookContext";
import { Page, Problem } from "../ui/Layout";
import {
  type SavedReportDefinition,
  useBalanceSheet,
  useCapitalGains,
  useIncomeExpense,
  useNetWorthChange,
  useProfitAndLoss,
  useSavedReport,
  useSavedReports,
} from "./api";
import { BalanceSheetReport } from "./BalanceSheetReport";
import { IncomeExpenseReport } from "./IncomeExpenseReport";
import { NetWorthChangeReport } from "./NetWorthChangeReport";
import { CapitalGainsReport } from "./CapitalGainsReport";
import { negative } from "./parts";
import { resolve, today } from "./period";
import { ProfitAndLossReport } from "./ProfitAndLossReport";
import { ReportEditor, SavedReportView } from "./SavedReport";

const REPORTS = [
  { id: "income-expense", title: "Income vs. expenses", company: false },
  { id: "net-worth-change", title: "Net worth change", company: false },
  { id: "capital-gains", title: "Capital gains", company: false },
  { id: "profit-and-loss", title: "Profit and loss", company: true },
  { id: "balance-sheet", title: "Balance sheet", company: true },
] as const;

type Icon = "flow" | "pnl" | "sheet" | "worth" | "gains" | "list";

function Glyph({ icon }: { icon: Icon }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className="report-tile-icon">
      {icon === "flow" && <path d="M4 17l5-5 4 3 7-8M15 7h5v5" />}
      {icon === "pnl" && <path d="M5 20V10M10 20V4M15 20v-7M20 20v-11" />}
      {icon === "sheet" && <path d="M4 5h16v14H4zM4 10h16M12 10v9" />}
      {icon === "worth" && <path d="M12 3v18M7 8l5-5 5 5M5 21h14" />}
      {icon === "gains" && <path d="M4 19h16M6 15l4-4 3 3 5-6M14 8h4v4" />}
      {icon === "list" && <path d="M9 6h11M9 12h11M9 18h11M4 6h1M4 12h1M4 18h1" />}
    </svg>
  );
}

function Tile({ to, icon, title, period, children }: { to: string; icon: Icon; title: string; period: string; children: ReactNode }) {
  return (
    <Link to={to} className="card report-tile">
      <div className="report-tile-head">
        <Glyph icon={icon} />
        <h2>{title}</h2>
        <span className="report-chip">{period}</span>
      </div>
      <div className="report-tile-body">{children}</div>
      <span className="report-tile-open">Open report →</span>
    </Link>
  );
}

const amount = (v: string | null | undefined) => (v == null ? "…" : money(v));
const size = (v: string | null | undefined) => (v == null ? 0 : Math.abs(Number(v)));

/** The headline figure */
function Hero({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div className="report-hero">
      <span>{label}</span>
      <strong className={negative(value)}>{amount(value)}</strong>
    </div>
  );
}

/** Two or three figures as bars on one scale */
function Bars({ rows }: { rows: { label: string; value: string | null | undefined; tone: "in" | "out" | "neutral" }[] }) {
  const max = Math.max(...rows.map((r) => size(r.value)), 0);
  return (
    <div className="report-bars">
      {rows.map((r) => (
        <div key={r.label} className="report-bar">
          <span className="report-bar-label">{r.label}</span>
          <span className="report-bar-track">
            <span className={`report-bar-fill ${r.tone}`} style={{ width: `${max ? Math.max((size(r.value) / max) * 100, 2) : 0}%` }} />
          </span>
          <span className={`report-bar-value ${negative(r.value)}`}>{amount(r.value)}</span>
        </div>
      ))}
    </div>
  );
}

function IncomeExpenseTile({ book }: { book: string }) {
  const { start, end } = resolve("mtd");
  const q = useIncomeExpense(book, start, end);
  const top = q.data?.expenses.rows.slice(0, 3) ?? [];
  return (
    <Tile to={bookPath(book, "/reports/income-expense")} icon="flow" title="Income vs. expenses" period="Month to date">
      <Hero label="Net" value={q.data?.net} />
      <Bars
        rows={[
          { label: "Income", value: q.data?.income.total, tone: "in" },
          { label: "Expenses", value: q.data?.expenses.total, tone: "out" },
        ]}
      />
      {q.error ? (
        <p className="muted small">{q.error.message}</p>
      ) : q.data && top.length === 0 ? (
        <p className="report-empty">No spending yet this month.</p>
      ) : (
        top.length > 0 && (
          <div className="report-teaser">
            <span className="report-teaser-title">Top spending</span>
            <ul>
              {top.map((r) => (
                <li key={r.category}>
                  <span>{r.category}</span>
                  <span>{money(r.amount)}</span>
                </li>
              ))}
            </ul>
          </div>
        )
      )}
    </Tile>
  );
}

function NetWorthChangeTile({ book }: { book: string }) {
  const { start, end } = resolve("mtd");
  const q = useNetWorthChange(book, start, end);
  const top = q.data?.parts.slice(0, 3) ?? [];
  return (
    <Tile to={bookPath(book, "/reports/net-worth-change")} icon="worth" title="Net worth change" period="Month to date">
      <Hero label="Change" value={q.data?.change} />
      {q.error ? (
        <p className="muted small">{q.error.message}</p>
      ) : q.data && top.length === 0 ? (
        <p className="report-empty">No change yet this month.</p>
      ) : (
        <Bars rows={top.map((p) => ({ label: p.name, value: p.amount, tone: p.amount.startsWith("-") ? "out" : "in" }))} />
      )}
      {q.data && (
        <div className="report-teaser">
          <ul>
            <li>
              <span>Net worth</span>
              <span>
                {money(q.data.start_net_worth)} → {money(q.data.end_net_worth)}
              </span>
            </li>
          </ul>
        </div>
      )}
    </Tile>
  );
}

function CapitalGainsTile({ book }: { book: string }) {
  const { start, end } = resolve("ytd");
  const q = useCapitalGains(book, start, end, false);
  const top = q.data?.sections.flatMap((s) => s.assets.map((a) => ({ ...a, term: s.name }))) ?? [];
  top.sort((a, b) => Math.abs(Number(b.gain)) - Math.abs(Number(a.gain)));
  return (
    <Tile to={bookPath(book, "/reports/capital-gains")} icon="gains" title="Capital gains" period="Year to date">
      <Hero label="Total" value={q.data?.summary.total} />
      <Bars
        rows={[
          { label: "Short-term", value: q.data?.summary.short, tone: q.data?.summary.short.startsWith("-") ? "out" : "in" },
          { label: "Long-term", value: q.data?.summary.long, tone: q.data?.summary.long.startsWith("-") ? "out" : "in" },
        ]}
      />
      {q.error ? (
        <p className="muted small">{q.error.message}</p>
      ) : q.data && top.length === 0 ? (
        <p className="report-empty">No sales this year.</p>
      ) : (
        top.length > 0 && (
          <div className="report-teaser">
            <span className="report-teaser-title">Largest by asset</span>
            <ul>
              {top.slice(0, 3).map((a) => (
                <li key={`${a.term}:${a.id}`}>
                  <span>
                    {a.name} <span className="muted">· {a.term.toLowerCase()}</span>
                  </span>
                  <span className={negative(a.gain)}>{money(a.gain)}</span>
                </li>
              ))}
            </ul>
          </div>
        )
      )}
    </Tile>
  );
}

function ProfitAndLossTile({ book }: { book: string }) {
  const { start, end } = resolve("ytd");
  const q = useProfitAndLoss(book, start, end);
  const gross = q.data?.blocks.find((b) => b.id === "gross_profit");
  return (
    <Tile to={bookPath(book, "/reports/profit-and-loss?period=ytd")} icon="pnl" title="Profit and loss" period="Year to date">
      <Hero label="Net income" value={q.data?.net_income} />
      <Bars
        rows={[
          { label: "Income", value: q.data?.income, tone: "in" },
          { label: "Expenses", value: q.data?.expenses, tone: "out" },
        ]}
      />
      {gross && gross.kind === "subtotal" && (
        <div className="report-teaser">
          <ul>
            <li>
              <span>Gross profit</span>
              <span>{money(gross.amount)}</span>
            </li>
          </ul>
        </div>
      )}
      {q.error && <p className="muted small">{q.error.message}</p>}
    </Tile>
  );
}

function BalanceSheetTile({ book }: { book: string }) {
  const q = useBalanceSheet(book, today());
  return (
    <Tile to={bookPath(book, "/reports/balance-sheet")} icon="sheet" title="Balance sheet" period="Today">
      <Hero label="Equity" value={q.data?.total_equity} />
      <Bars
        rows={[
          { label: "Assets", value: q.data?.total_assets, tone: "in" },
          { label: "Liabilities", value: q.data?.total_liabilities, tone: "out" },
        ]}
      />
      {q.error && <p className="muted small">{q.error.message}</p>}
    </Tile>
  );
}

/** A saved report: its total for the year to date and its largest categories */
function SavedReportTile({ book, report }: { book: string; report: SavedReportDefinition }) {
  const { start, end } = resolve("ytd");
  const q = useSavedReport(book, report.id, start, end);
  const side = q.data && q.data.expenses.rows.length === 0 && q.data.income.rows.length > 0 ? q.data.income : q.data?.expenses;
  const top = side?.rows.slice(0, 3) ?? [];
  return (
    <Tile to={bookPath(book, `/reports/saved/${encodeURIComponent(report.id)}?period=ytd`)} icon="list" title={report.title} period="Year to date">
      <Hero label="Total" value={side?.total} />
      {q.error ? (
        <p className="muted small">{q.error.message}</p>
      ) : q.data && top.length === 0 ? (
        <p className="report-empty">Nothing in these categories this year.</p>
      ) : (
        top.length > 0 && (
          <div className="report-teaser">
            <span className="report-teaser-title">Largest</span>
            <ul>
              {top.map((r) => (
                <li key={r.category}>
                  <span>{r.category}</span>
                  <span className={negative(r.amount)}>{money(r.amount)}</span>
                </li>
              ))}
            </ul>
          </div>
        )
      )}
    </Tile>
  );
}

export function ReportsPage() {
  const { id, book, books } = useBook();
  useEffect(() => {
    document.title = `Reports · ${book?.name ?? id} · FinSoft`;
  }, [book?.name, id]);
  if (books.data && !book) return <Problem title="Books not found" message={`There are no books named “${id}”.`} />;
  const company = book?.kind === "company";
  return <ReportsList id={id} name={book?.name ?? id} company={company} />;
}

function ReportsList({ id, name, company }: { id: string; name: string; company: boolean }) {
  const saved = useSavedReports(id);
  const [making, setMaking] = useState(false);
  const navigate = useNavigate();
  return (
    <Page
      eyebrow={name}
      title="Reports"
      meta={company ? "Company statements, spending, net worth and gains" : "Spending, income, net worth and gains"}
      aside={
        !making && (
          <button className="primary" onClick={() => setMaking(true)}>
            New report
          </button>
        )
      }
    >
      {making && (
        <ReportEditor
          book={id}
          onDone={(made) => {
            setMaking(false);
            if (made) navigate(bookPath(id, `/reports/saved/${encodeURIComponent(made)}?period=ytd`));
          }}
        />
      )}
      {saved.error && <p className="muted small">Saved reports: {saved.error.message}</p>}
      <div className="report-tiles">
        <IncomeExpenseTile book={id} />
        <NetWorthChangeTile book={id} />
        <CapitalGainsTile book={id} />
        {company && <ProfitAndLossTile book={id} />}
        {company && <BalanceSheetTile book={id} />}
        {saved.data?.reports.map((r) => <SavedReportTile key={r.id} book={id} report={r} />)}
      </div>
    </Page>
  );
}

/** /b/:book/reports/saved/:saved */
export function SavedReportRoute() {
  const { saved: wanted } = useParams();
  const { id, book, books } = useBook();
  const saved = useSavedReports(id);
  if (books.data && !book) return <Problem title="Books not found" message={`There are no books named “${id}”.`} />;
  if (saved.error) return <Problem title="Unable to load this report" message={saved.error.message} />;
  if (!saved.data) return null;
  const report = saved.data.reports.find((r) => r.id === wanted);
  if (!report)
    return (
      <Problem title="Unable to load this report" message="This book has no such report.">
        <Link to={bookPath(id, "/reports")}>Back to reports</Link>
      </Problem>
    );
  return <SavedReportView key={report.id} book={id} report={report} />;
}

/** /b/:book/reports/:report */
export function ReportRoute() {
  const { report } = useParams();
  const { id, book, books } = useBook();
  const known = REPORTS.find((r) => r.id === report);
  if (books.data && !book) return <Problem title="Books not found" message={`There are no books named “${id}”.`} />;
  if (!known || (known.company && book && book.kind !== "company"))
    return (
      <Problem title="Unable to load this report" message="This book has no such report.">
        <Link to={bookPath(id, "/reports")}>Back to reports</Link>
      </Problem>
    );
  if (known.id === "income-expense") return <IncomeExpenseReport book={id} />;
  if (known.id === "net-worth-change") return <NetWorthChangeReport book={id} />;
  if (known.id === "capital-gains") return <CapitalGainsReport book={id} />;
  if (!book) return null;
  if (known.id === "profit-and-loss") return <ProfitAndLossReport book={id} bookName={book.name} />;
  return <BalanceSheetReport book={id} bookName={book.name} />;
}
