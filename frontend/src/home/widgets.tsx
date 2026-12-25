// Home page widgets. Each is self-contained (its own report query and controls); the Home page lays
// out whatever HOME_WIDGETS lists for the book's kind. Add a widget by appending to that list.
import { Fragment, useState, type ComponentType, type ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import { date, money } from "../api";
import {
  useAccountTree,
  useReport,
  type IncomeExpenseReport,
  type NetWorthDriversReport,
  type NetWorthReport,
  type PartsReport,
  type TopExpensesReport,
} from "../books/api";
import { bookPath } from "../books/BookContext";
import { today } from "../reports/period";
import { BarList, BarListTotal, type BarItem } from "../charts/BarList";
import { ColumnChart, Legend } from "../charts/ColumnChart";
import { DonutChart } from "../charts/DonutChart";
import { INK, SERIES } from "../charts/scale";
import { Empty, Section } from "../ui/Layout";
import { GroupRow, SubgroupRow, TotalRow } from "../ui/GroupedTable";

export type WidgetProps = { book: string };
export type Widget = {
  id: string;
  title: string;
  span: "full" | "half" | "wide" | "narrow"; // wide and narrow share a row (two thirds, one third)
  component: ComponentType<WidgetProps>;
  /** Book kinds that show it unless the book chose its own sections (all kinds when absent) */
  kinds?: string[];
};

const RANGES = [
  { label: "1Y", months: 12 },
  { label: "2Y", months: 24 },
  { label: "5Y", months: 60 },
  { label: "10Y", months: 120 },
  { label: "All", months: 0 },
];

function RangePicker({
  value,
  onChange,
}: {
  value: number;
  onChange: (m: number) => void;
}) {
  return (
    <div className="segmented" role="group" aria-label="Time range">
      {RANGES.map((r) => (
        <button
          key={r.label}
          aria-pressed={value === r.months}
          onClick={() => onChange(r.months)}
        >
          {r.label}
        </button>
      ))}
    </div>
  );
}

function Card({
  title,
  subtitle,
  tools,
  children,
  loading,
  error,
  flush,
}: {
  title: string;
  subtitle?: ReactNode;
  tools?: ReactNode;
  children: ReactNode;
  loading?: boolean;
  error?: Error | null;
  flush?: boolean;
}) {
  return (
    <Section title={title} meta={subtitle} tools={tools} flush={flush}>
      {error ? (
        <Empty>{error.message}</Empty>
      ) : loading ? (
        <Empty>
          <span className="spinner" /> Loading…
        </Empty>
      ) : (
        children
      )}
    </Section>
  );
}

/** A report for one calendar month (``YYYY-MM``) through ``end`` (the month's last day, or today in this month). */
function monthReport(book: string, report: string, month: string, end?: string) {
  const [y, m] = month.split("-").map(Number);
  const last = `${month}-${String(new Date(Date.UTC(y, m, 0)).getUTCDate()).padStart(2, "0")}`;
  const now = today();
  const through = end ?? (last < now ? last : now);
  return bookPath(book, `/reports/${report}?${new URLSearchParams({ period: "custom", start: `${month}-01`, end: through })}`);
}

function NetWorthWidget({ book }: WidgetProps) {
  const navigate = useNavigate();
  const [months, setMonths] = useState(12);
  const report = useReport<NetWorthReport>(book, "net-worth-by-month", months);
  const bars = [
    { key: "assets", name: "Assets", color: SERIES[0] },
    { key: "liabilities", name: "Liabilities", color: SERIES[1] },
  ];
  const line = { key: "net_worth", name: "Net worth", color: INK };
  const rows = report.data?.rows ?? [];
  const last = rows[rows.length - 1];
  return (
    <Card
      title="Net worth by month"
      subtitle={
        last && (
          <>
            {money(last.net_worth, 0)} on {date(last.day)}
          </>
        )
      }
      tools={<RangePicker value={months} onChange={setMonths} />}
      loading={report.isLoading}
      error={report.error}
    >
      <Legend items={[...bars, { ...line, line: true }]} />
      <ColumnChart
        rows={rows}
        bars={bars}
        line={line}
        layout="diverging"
        label="Assets, liabilities and net worth by month"
        selectHint="net worth change"
        onSelect={(r) => navigate(monthReport(book, "net-worth-change", r.month, r.day))}
      />
    </Card>
  );
}

function IncomeExpenseWidget({ book }: WidgetProps) {
  const navigate = useNavigate();
  const [months, setMonths] = useState(12);
  const report = useReport<IncomeExpenseReport>(
    book,
    "income-vs-expenses",
    months,
  );
  const bars = [
    { key: "income", name: "Income", color: SERIES[2] },
    { key: "expenses", name: "Expenses", color: SERIES[1] },
  ];
  const rows = report.data?.rows ?? [];
  return (
    <Card
      title="Income vs. expenses"
      tools={<RangePicker value={months} onChange={setMonths} />}
      loading={report.isLoading}
      error={report.error}
    >
      <Legend items={bars} />
      <ColumnChart
        rows={rows}
        bars={bars}
        layout="grouped"
        label="Income and expenses by month"
        selectHint="month's income and expenses"
        onSelect={(r) => navigate(monthReport(book, "income-expense", r.month))}
      />
    </Card>
  );
}

/** The widgets' periods; each id is also the reports' period preset of the same days. */
const PERIODS = [
  { id: "1d", label: "1D", text: "day" },
  { id: "7d", label: "7D", text: "7 days" },
  { id: "1m", label: "1M", text: "month" },
  { id: "3m", label: "3M", text: "3 months" },
  { id: "6m", label: "6M", text: "6 months" },
  { id: "12m", label: "12M", text: "12 months" },
] as const;
type PeriodId = (typeof PERIODS)[number]["id"];
const DEFAULT_PERIOD: PeriodId = "1m";
const periodText = (id: PeriodId) => PERIODS.find((p) => p.id === id)!.text;

/** A report with the widget's period, optionally with one of its rows opened. */
const reportLink = (book: string, report: string, period: PeriodId, open?: string) =>
  bookPath(book, `/reports/${report}?${new URLSearchParams({ period, ...(open && { open }) })}`);
const TOP = 5;

function PeriodPicker({
  value,
  onChange,
}: {
  value: PeriodId;
  onChange: (p: PeriodId) => void;
}) {
  return (
    <div className="segmented" role="group" aria-label="Period">
      {PERIODS.map((p) => (
        <button key={p.id} aria-pressed={value === p.id} onClick={() => onChange(p.id)}>
          {p.label}
        </button>
      ))}
    </div>
  );
}

const signed = (value: string) =>
  value.startsWith("-") || Number(value) === 0
    ? money(value, 0)
    : `+${money(value, 0)}`;

/** The remainder of a ranked list as one row, so the rows add up to the total. */
function everythingElse(
  amounts: string[],
  share?: (sum: number) => string | undefined,
): BarItem[] {
  if (!amounts.length) return [];
  const sum = amounts.reduce((s, a) => s + Number(a), 0);
  return [
    {
      id: "everything-else",
      name: "Everything else",
      amount: sum.toFixed(2),
      note: share?.(sum),
      rest: true,
    },
  ];
}

const percent = (part: number, whole: number) =>
  whole > 0 && part > 0 ? `${Math.round((part / whole) * 100)}%` : undefined;

/** What changed net worth most over the chosen period: income, expenses, each asset class's market change, and
 * transfers; the top few by size, then everything else. */
function NetWorthDriversWidget({ book }: WidgetProps) {
  const [periodId, setPeriodId] = useState<PeriodId>(DEFAULT_PERIOD);
  const report = useReport<NetWorthDriversReport>(book, "net-worth-drivers");
  const period = report.data?.periods.find((p) => p.id === periodId);
  const drivers = period?.drivers ?? [];
  const rest = drivers.slice(TOP);
  return (
    <Card
      title="Net worth change"
      tools={<PeriodPicker value={periodId} onChange={setPeriodId} />}
      loading={report.isLoading}
      error={report.error}
    >
      {period && (
        <BarListTotal
          value={signed(period.change)}
          caption={`Since ${date(period.start)}`}
          title={`${money(period.start_net_worth)} on ${date(period.start)} → ${money(period.end_net_worth)} on ${date(period.end)}`}
        />
      )}
      {period && !drivers.length ? (
        <Empty>No change in this period.</Empty>
      ) : (
        <BarList
          items={[
            ...drivers.slice(0, TOP).map((d) => ({ ...d, to: reportLink(book, "net-worth-change", periodId, d.id) })),
            ...everythingElse(rest.map((d) => d.amount)).map((r) => ({
              ...r,
              name: `Everything else (${rest.map((d) => d.name).join(", ")})`,
              to: reportLink(book, "net-worth-change", periodId),
            })),
          ]}
          color={SERIES[2]}
          negativeColor={SERIES[1]}
          label={`Largest changes to net worth over the last ${periodText(periodId)}`}
        />
      )}
      {period && drivers.length > 0 && (
        <p className="bar-list-foot muted">
          <Link to={reportLink(book, "net-worth-change", periodId)}>Full report</Link>
        </p>
      )}
    </Card>
  );
}

/** The largest top-level expense categories over the chosen period, then everything else. */
function TopExpensesWidget({ book }: WidgetProps) {
  const [periodId, setPeriodId] = useState<PeriodId>(DEFAULT_PERIOD);
  const report = useReport<TopExpensesReport>(book, "top-expenses");
  const period = report.data?.periods.find((p) => p.id === periodId);
  const rows = period?.categories ?? [];
  const total = Number(period?.total ?? 0);
  return (
    <Card
      title="Top expenses"
      tools={<PeriodPicker value={periodId} onChange={setPeriodId} />}
      loading={report.isLoading}
      error={report.error}
    >
      {period && (
        <BarListTotal
          value={money(period.total, 0)}
          caption={`Spent since ${date(period.start)}`}
        />
      )}
      {period && !rows.length ? (
        <Empty>No expenses in this period.</Empty>
      ) : (
        <>
          <BarList
            items={[
              ...rows.slice(0, TOP).map((r) => ({
                id: r.id,
                name: r.category,
                amount: r.amount,
                note: r.share ? `${Math.round(Number(r.share))}%` : undefined,
                to: reportLink(book, "income-expense", periodId, r.category),
              })),
              ...everythingElse(
                rows.slice(TOP).map((r) => r.amount),
                (sum) => percent(sum, total),
              ).map((r) => ({ ...r, to: reportLink(book, "income-expense", periodId) })),
            ]}
            color={SERIES[1]}
            label={`Largest expense categories over the last ${periodText(periodId)}`}
          />
          <p className="bar-list-foot muted">
            <Link to={reportLink(book, "income-expense", periodId)}>All categories</Link>
          </p>
        </>
      )}
    </Card>
  );
}

function partsWidget(report: string, title: string) {
  return function PartsWidget({ book }: WidgetProps) {
    const data = useReport<PartsReport>(book, report);
    return (
      <Card
        title={title}
        subtitle={data.data && <>On {date(data.data.as_of)}</>}
        loading={data.isLoading}
        error={data.error}
      >
        {data.data && (
          <DonutChart
            parts={data.data.parts}
            total={data.data.total}
            label={title}
          />
        )}
      </Card>
    );
  };
}

function AccountGroupsWidget({ book }: WidgetProps) {
  const tree = useAccountTree(book);
  return (
    <Card
      title="Accounts"
      subtitle={tree.data && <>Balances on {date(tree.data.as_of)}</>}
      loading={tree.isLoading}
      error={tree.error}
      flush
    >
      {tree.data && (
        <table className="groups-table grouped">
          <thead>
            <tr>
              <th>Account</th>
              <th className="numeric">Balance</th>
            </tr>
          </thead>
          <tbody>
            {tree.data.groups
              .filter((g) => g.subgroups.some((s) => s.accounts.length))
              .map((g) => (
                <Fragment key={g.id}>
                  <GroupRow name={g.name} total={money(g.balance)} />
                  {g.subgroups
                    .filter((s) => s.accounts.length)
                    .map((s) => (
                      <Fragment key={s.id}>
                        <SubgroupRow name={s.name} total={money(s.balance)} />
                        {s.accounts.map((a) => (
                          <tr key={a.id}>
                            <td>
                              <Link
                                className="row-link"
                                to={bookPath(
                                  book,
                                  `/accounts/${encodeURIComponent(a.id)}`,
                                )}
                              >
                                {a.name}
                              </Link>
                              {a.children && (
                                <small>{a.children.length} wallets</small>
                              )}
                            </td>
                            <td className="numeric">{money(a.balance)}</td>
                          </tr>
                        ))}
                      </Fragment>
                    ))}
                </Fragment>
              ))}
            <TotalRow name="Net worth" total={money(tree.data.net_worth)} />
          </tbody>
        </table>
      )}
    </Card>
  );
}

export const HOME_WIDGETS: Widget[] = [
  {
    id: "net-worth",
    title: "Net worth by month",
    span: "wide",
    component: NetWorthWidget,
  },
  {
    id: "net-worth-drivers",
    title: "Net worth change",
    span: "narrow",
    component: NetWorthDriversWidget,
  },
  {
    id: "income-expenses",
    title: "Income vs. expenses",
    span: "wide",
    component: IncomeExpenseWidget,
  },
  {
    id: "top-expenses",
    title: "Top expenses",
    span: "narrow",
    component: TopExpensesWidget,
  },
  {
    id: "assets-by-bucket",
    title: "Assets by group",
    span: "half",
    component: partsWidget("assets-by-bucket", "Assets by group"),
    kinds: ["personal"],
  },
  {
    id: "assets-by-class",
    title: "Assets by class",
    span: "half",
    component: partsWidget("assets-by-class", "Assets by class"),
    kinds: ["personal"],
  },
  {
    id: "accounts",
    title: "Accounts",
    span: "full",
    component: AccountGroupsWidget,
  },
];

/** The sections a book of this kind shows when it has not chosen its own */
export const defaultWidgets = (kind: string) =>
  HOME_WIDGETS.filter((w) => !w.kinds || w.kinds.includes(kind)).map(
    (w) => w.id,
  );
