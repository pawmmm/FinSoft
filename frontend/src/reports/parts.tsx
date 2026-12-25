// Pieces the reports share: the report page frame, the period picker, and the drill-down from a category to its
// sub-categories, from a sub-category (or a category without any) to its payees (or, for capital gains, the assets
// sold) and from there to its transactions, each of which opens its register.
import { Fragment, useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import { date, money } from "../api";
import { bookPath, useBook } from "../books/BookContext";
import { Page } from "../ui/Layout";
import { type CategoryRow, useCategoryTransactions, useGroups } from "./api";
import { PERIODS, type Period, type PeriodId } from "./period";

export const negative = (v: string | null | undefined) => (v?.startsWith("-") ? "negative" : "");
/** An exact decimal string with its sign turned */
export const flip = (v: string) => (v.startsWith("-") ? v.slice(1) : /[1-9]/.test(v) ? `-${v}` : v);

/** A report's page: back to Reports, the title, the period line, its figures and tools */
export function ReportPage({
  title,
  meta,
  tools,
  figures,
  children,
}: {
  title: string;
  meta: ReactNode;
  tools: ReactNode;
  figures?: ReactNode;
  children: ReactNode;
}) {
  const { id, book } = useBook();
  useEffect(() => {
    document.title = `${title} · ${book?.name ?? id} · FinSoft`;
  }, [title, book?.name, id]);
  return (
    <Page
      className="report-page"
      eyebrow={
        <>
          <Link to={bookPath(id, "/reports")}>Reports</Link> · {book?.name ?? id}
        </>
      }
      title={title}
      meta={meta}
      aside={figures}
    >
      <div className="report-toolbar">{tools}</div>
      {children}
    </Page>
  );
}

export function PeriodPicker({ period, onChange }: { period: Period; onChange: (next: Partial<Period>) => void }) {
  return (
    <div className="period-picker">
      <label className="field-inline">
        <span>Period</span>
        <select aria-label="Period" value={period.id} onChange={(e) => onChange({ id: e.target.value as PeriodId })}>
          {PERIODS.map((p) => (
            <option key={p.id} value={p.id}>
              {p.label}
            </option>
          ))}
        </select>
      </label>
      {period.id === "custom" && (
        <span className="period-dates">
          <input
            type="date"
            aria-label="Start date"
            value={period.start}
            max={period.end}
            onChange={(e) => e.target.value && onChange({ start: e.target.value })}
          />
          <span className="muted">to</span>
          <input
            type="date"
            aria-label="End date"
            value={period.end}
            min={period.start}
            onChange={(e) => e.target.value && onChange({ end: e.target.value })}
          />
        </span>
      )}
    </div>
  );
}

export const periodText = (start: string, end: string) => `${date(start)} – ${date(end)}`;

/** A toggle in a table's first cell */
export function Toggle({ open, onClick, children }: { open: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button className="chain-toggle drill-toggle" aria-expanded={open} onClick={onClick}>
      <span className="caret" />
      <span className="drill-name">{children}</span>
    </button>
  );
}

export function useOpenSet(initial: string[] = []) {
  const [open, setOpen] = useState<Set<string>>(() => new Set(initial));
  const toggle = (k: string) =>
    setOpen((o) => {
      const next = new Set(o);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  return [open, toggle] as const;
}

function StateRow({ depth, columns, children }: { depth: number; columns: number; children: ReactNode }) {
  return (
    <tr className={`drill-row drill-${depth}`}>
      <td colSpan={columns} className="muted">
        {children}
      </td>
    </tr>
  );
}

const TxAmount = ({ value }: { value: string }) => (
  <td className={`num ${negative(value)}`} title={value}>
    {money(value)}
  </td>
);
const Filler = ({ n }: { n: number }) => <>{Array.from({ length: n }, (_, i) => <td key={i} />)}</>;

/** A per month or per year figure (saved reports) */
export const RateCell = ({ value }: { value: string | null | undefined }) => (
  <td className={`num ${negative(value)}`} title={value ?? undefined}>
    {value == null ? "—" : money(value)}
  </td>
);

/** Saved reports: which parts count. A key is a category id, or "<category id>:own" for what was posted to the
 * category itself. */
export type Include = { on: (key: string) => boolean; toggle: (key: string) => void };

/** The last cell of a saved report's row: a check box that counts the part in, or leaves it out */
export function IncludeCell({ include, id, label, disabled = false }: { include: Include; id: string; label: string; disabled?: boolean }) {
  return (
    <td className="include-cell">
      <input
        type="checkbox"
        aria-label={`Include ${label}`}
        title={disabled ? "The category is left out" : include.on(id) ? "Counted: click to leave out" : "Left out: click to count"}
        checked={include.on(id)}
        disabled={disabled}
        onChange={() => include.toggle(id)}
      />
    </td>
  );
}
const PAGE = 50;

/** What an open category shows: its sub-categories, largest first (with what was posted to the category itself as
 * one more row), each opening to its payees; a category without sub-categories opens straight to its payees.
 * ``depth`` is the indent; ``after`` the number of table cells after the amount. */
export function CategoryChildren({
  book,
  row,
  start,
  end,
  depth = 1,
  after = 0,
  flipped = false,
  include,
  monthly = false,
}: {
  book: string;
  row: CategoryRow;
  start: string;
  end: string;
  depth?: number;
  after?: number;
  /** Show amounts with their sign turned (spending as a fall in net worth) */
  flipped?: boolean;
  /** Saved reports: a check box at the end of each sub-category's row (the last of the ``after`` cells) */
  include?: Include;
  /** Saved reports: each sub-category's amount per month and per year (the first two of the ``after`` cells) */
  monthly?: boolean;
}) {
  const [open, toggle] = useOpenSet();
  if (!row.subcategories.length)
    return <GroupRows book={book} accounts={row.accounts} start={start} end={end} depth={depth} after={after} flipped={flipped} />;
  const children = [
    ...row.subcategories.map((s) => ({
      id: s.id,
      key: s.id,
      name: s.name.replaceAll(":", " › "),
      amount: s.amount,
      perMonth: s.per_month ?? null,
      perYear: s.per_year ?? null,
      itself: false,
    })),
    ...(row.own && row.id
      ? [{ id: row.id, key: `${row.id}:own`, name: `${row.category} itself`, amount: row.own, perMonth: row.own_per_month ?? null, perYear: row.own_per_year ?? null, itself: true }]
      : []),
  ].sort((a, b) => Number(b.amount) - Number(a.amount));
  const shown = (v: string) => (flipped ? flip(v) : v);
  return (
    <>
      {children.map((c) => (
        <Fragment key={c.key}>
          <tr className={`drill-row drill-${depth} drill-sub ${include && (!include.on(c.key) || !include.on(row.id ?? "")) ? "is-excluded" : ""}`}>
            <td>
              <Toggle open={open.has(c.id)} onClick={() => toggle(c.id)}>
                {c.itself ? (
                  <span title="Posted to the category, not to one of its sub-categories">
                    {row.category} <span className="muted">(no sub-category)</span>
                  </span>
                ) : (
                  c.name
                )}
              </Toggle>
            </td>
            <TxAmount value={shown(c.amount)} />
            {monthly && (
              <>
                <RateCell value={c.perMonth} />
                <RateCell value={c.perYear} />
              </>
            )}
            {include ? (
              <>
                <Filler n={after - 1 - (monthly ? 2 : 0)} />
                <IncludeCell include={include} id={c.key} label={c.itself ? `${row.category} (no sub-category)` : c.name} disabled={!include.on(row.id ?? "")} />
              </>
            ) : (
              <Filler n={after - (monthly ? 2 : 0)} />
            )}
          </tr>
          {open.has(c.id) && (
            <GroupRows book={book} accounts={[c.id]} start={start} end={end} depth={depth + 1} after={after} flipped={flipped} />
          )}
        </Fragment>
      ))}
    </>
  );
}

/** The categories' payees in the period — or, for capital gains, the assets sold — largest first; each opens to its
 * transactions. ``depth`` is the indent; ``after`` the number of table cells after the amount. */
export function GroupRows({
  book,
  accounts,
  start,
  end,
  depth = 1,
  after = 0,
  flipped = false,
}: {
  book: string;
  accounts: string[];
  start: string;
  end: string;
  depth?: number;
  after?: number;
  /** Show amounts with their sign turned (spending as a fall in net worth) */
  flipped?: boolean;
}) {
  const q = useGroups(book, accounts, start, end);
  const shownAmount = (v: string) => (flipped ? flip(v) : v);
  const [open, toggle] = useOpenSet();
  const [shown, setShown] = useState(PAGE);
  const columns = 2 + after;
  if (q.isLoading)
    return (
      <StateRow depth={depth} columns={columns}>
        Loading…
      </StateRow>
    );
  if (q.error)
    return (
      <StateRow depth={depth} columns={columns}>
        Unable to load: {q.error.message}
      </StateRow>
    );
  const { groups, by } = q.data!;
  if (!groups.length)
    return (
      <StateRow depth={depth} columns={columns}>
        Nothing in this period.
      </StateRow>
    );
  const id = (k: string | null) => k ?? "\u0000";
  const blank = by === "asset" ? "Unknown asset" : "No payee";
  return (
    <>
      {groups.slice(0, shown).map((g) => (
        <Fragment key={id(g.key)}>
          <tr className={`drill-row drill-${depth}`}>
            <td>
              <Toggle open={open.has(id(g.key))} onClick={() => toggle(id(g.key))}>
                {g.key ?? <span className="muted">{blank}</span>}
                <span className="muted small"> · {g.count}</span>
              </Toggle>
            </td>
            <td className={`num ${negative(shownAmount(g.amount))}`}>{money(shownAmount(g.amount))}</td>
            <Filler n={after} />
          </tr>
          {open.has(id(g.key)) && (
            <TransactionRows
              book={book}
              accounts={accounts}
              groupKey={g.key}
              start={start}
              end={end}
              depth={depth + 1}
              after={after}
              flipped={flipped}
            />
          )}
        </Fragment>
      ))}
      {groups.length > shown && (
        <tr className={`drill-row drill-${depth}`}>
          <td colSpan={columns}>
            <button className="link-button" onClick={() => setShown(groups.length)}>
              Show all {groups.length} {by === "asset" ? "assets" : "payees"}
            </button>
          </td>
        </tr>
      )}
    </>
  );
}

/** One group's transactions, oldest first; a click opens the transaction in its account's register */
function TransactionRows({
  book,
  accounts,
  groupKey,
  start,
  end,
  depth,
  after,
  flipped,
}: {
  book: string;
  accounts: string[];
  groupKey: string | null;
  start: string;
  end: string;
  depth: number;
  after: number;
  flipped: boolean;
}) {
  const q = useCategoryTransactions(book, accounts, groupKey, start, end);
  const navigate = useNavigate();
  const [shown, setShown] = useState(200);
  const columns = 2 + after;
  if (q.isLoading)
    return (
      <StateRow depth={depth} columns={columns}>
        Loading transactions…
      </StateRow>
    );
  if (q.error)
    return (
      <StateRow depth={depth} columns={columns}>
        Unable to load transactions: {q.error.message}
      </StateRow>
    );
  const { transactions: rows, by } = q.data!;
  const several = new Set(rows.map((t) => t.category_id)).size > 1;
  const href = (t: (typeof rows)[number]) =>
    t.account_id ? bookPath(book, `/accounts/${encodeURIComponent(t.account_id)}?entry=${encodeURIComponent(t.entry_id)}`) : null;
  return (
    <>
      {rows.slice(0, shown).map((t) => {
        const to = href(t);
        const detail = [by === "asset" ? t.payee : null, t.memo, t.accounts, several ? t.category : null].filter(Boolean).join(" · ");
        return (
          <tr
            key={t.line_id}
            className={`drill-row drill-${depth} drill-tx ${to ? "is-link" : ""}`}
            onClick={to ? () => navigate(to) : undefined}
            title={to ? "Open in the register" : undefined}
          >
            <td>
              {to ? (
                <Link to={to} className="tx-date" onClick={(e) => e.stopPropagation()}>
                  {date(t.date)}
                </Link>
              ) : (
                <span className="tx-date">{date(t.date)}</span>
              )}
              {detail && <span className="tx-detail muted">{detail}</span>}
            </td>
            <TxAmount value={flipped ? flip(t.amount) : t.amount} />
            <Filler n={after} />
          </tr>
        );
      })}
      {rows.length > shown && (
        <tr className={`drill-row drill-${depth}`}>
          <td colSpan={columns}>
            <button className="link-button" onClick={() => setShown(rows.length)}>
              Show all {rows.length} transactions
            </button>
          </td>
        </tr>
      )}
    </>
  );
}
