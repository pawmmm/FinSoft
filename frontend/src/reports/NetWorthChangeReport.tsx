// Net worth change for a period, in the parts Home's "Net worth change" shows — income, expenses, each asset class's
// market change, transfers and other — largest first, adding up to the change. Income and expenses open to their
// categories, then sub-categories, payees and transactions; an asset class to the assets or accounts whose value moved; transfers and
// other to the accounts on the other side, then their transactions. ``?open=<part>`` opens a part and scrolls to it.
import { Fragment, useEffect, useRef } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { date, money } from "../api";
import { bookPath } from "../books/BookContext";
import { Empty, Figure, Loading, Problem, Section } from "../ui/Layout";
import { type MarketItem, type NetWorthPart, type TransferRow, useNetWorthChange, useNetWorthTransfers } from "./api";
import { CategoryChildren, flip, negative, PeriodPicker, periodText, ReportPage, Toggle, useOpenSet } from "./parts";
import { usePeriod } from "./period";

const Amount = ({ value, strong = false }: { value: string; strong?: boolean }) => (
  <td className={`num ${negative(value)}`} title={value}>
    {strong ? <strong>{money(value)}</strong> : money(value)}
  </td>
);

function State({ depth, children }: { depth: number; children: React.ReactNode }) {
  return (
    <tr className={`drill-row drill-${depth}`}>
      <td colSpan={2} className="muted">
        {children}
      </td>
    </tr>
  );
}

function TransferTransactions({ book, account, start, end }: { book: string; account: string; start: string; end: string }) {
  const q = useNetWorthTransfers(book, account, start, end);
  const navigate = useNavigate();
  if (q.isLoading) return <State depth={3}>Loading transactions…</State>;
  if (q.error) return <State depth={3}>Unable to load transactions: {q.error.message}</State>;
  if (!q.data!.transactions.length) return <State depth={3}>No transactions in this period.</State>;
  return (
    <>
      {q.data!.transactions.map((t) => {
        const to = t.account_id ? bookPath(book, `/accounts/${encodeURIComponent(t.account_id)}?entry=${encodeURIComponent(t.entry_id)}`) : null;
        const detail = [t.payee, t.memo, t.account].filter(Boolean).join(" · ");
        return (
          <tr
            key={t.line_id}
            className={`drill-row drill-3 drill-tx ${to ? "is-link" : ""}`}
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
            <Amount value={t.amount} />
          </tr>
        );
      })}
    </>
  );
}

function MarketRow({ book, item }: { book: string; item: MarketItem }) {
  const single = item.accounts.length === 1 ? item.accounts[0] : null;
  const name = single ? <Link to={bookPath(book, `/accounts/${encodeURIComponent(single.id)}`)}>{item.name}</Link> : item.name;
  const where = item.kind === "asset" ? item.accounts.map((a) => a.name).join(", ") : null;
  return (
    <tr className="drill-row drill-1">
      <td>
        <span className="drill-name">{name}</span>
        <span
          className="tx-detail muted"
          title="Value at the start and end, and value moved in (+) or out (−) by trades and transfers at each day's price"
        >
          {money(item.start_value)} → {money(item.end_value)}
          {item.moved !== "0.00" && <> · moved {item.moved.startsWith("-") ? "out" : "in"} {money(item.moved.replace("-", ""))}</>}
          {where && <> · {where}</>}
        </span>
      </td>
      <Amount value={item.amount} />
    </tr>
  );
}

function TransferRows({ book, rows, start, end }: { book: string; rows: TransferRow[]; start: string; end: string }) {
  const [open, toggle] = useOpenSet();
  return (
    <>
      {rows.map((r) => (
        <Fragment key={r.id ?? "leftover"}>
          <tr className="drill-row drill-1">
            <td>
              {r.id ? (
                <Toggle open={open.has(r.id)} onClick={() => toggle(r.id!)}>
                  {r.name}
                  <span className="muted small"> · {r.count}</span>
                </Toggle>
              ) : (
                <span
                  className="drill-name muted"
                  title="Differences between a day's price and the amount posted, and value that appears when something gets a price"
                >
                  {r.name}
                </span>
              )}
            </td>
            <Amount value={r.amount} />
          </tr>
          {r.id && open.has(r.id) && <TransferTransactions book={book} account={r.id} start={start} end={end} />}
        </Fragment>
      ))}
    </>
  );
}

function CategoryRows({ book, part, start, end }: { book: string; part: Extract<NetWorthPart, { kind: "categories" }>; start: string; end: string }) {
  const [open, toggle] = useOpenSet();
  const spending = part.side === "expenses";
  return (
    <>
      {part.rows.map((r) => (
        <Fragment key={r.category}>
          <tr className="drill-row drill-1">
            <td>
              <Toggle open={open.has(r.category)} onClick={() => toggle(r.category)}>
                {r.category}
                {r.subcategories.length > 0 && <span className="muted small"> · {r.subcategories.map((s) => s.name).join(", ")}</span>}
              </Toggle>
            </td>
            <Amount value={spending ? flip(r.amount) : r.amount} />
          </tr>
          {open.has(r.category) && <CategoryChildren book={book} row={r} start={start} end={end} depth={2} flipped={spending} />}
        </Fragment>
      ))}
    </>
  );
}

function PartRows({ book, part, start, end, open, onToggle, anchor }: {
  book: string;
  part: NetWorthPart;
  start: string;
  end: string;
  open: boolean;
  onToggle: () => void;
  anchor: boolean;
}) {
  const row = useRef<HTMLTableRowElement>(null);
  useEffect(() => {
    if (anchor) row.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [anchor]);
  return (
    <>
      <tr ref={row} className={`nw-part ${open ? "is-open" : ""}`} id={`part-${part.id}`}>
        <td>
          {part.rows.length ? (
            <Toggle open={open} onClick={onToggle}>
              {part.name}
              <span className="muted small"> · {part.rows.length}</span>
            </Toggle>
          ) : (
            part.name
          )}
        </td>
        <Amount value={part.amount} strong />
      </tr>
      {open && part.kind === "categories" && <CategoryRows book={book} part={part} start={start} end={end} />}
      {open && part.kind === "market" && part.rows.map((i) => <MarketRow key={i.id} book={book} item={i} />)}
      {open && part.kind === "transfers" && <TransferRows book={book} rows={part.rows} start={start} end={end} />}
    </>
  );
}

export function NetWorthChangeReport({ book }: { book: string }) {
  const [period, setPeriod] = usePeriod();
  const [params] = useSearchParams();
  const wanted = params.get("open");
  const q = useNetWorthChange(book, period.start, period.end);
  const [open, toggle] = useOpenSet(wanted ? [wanted] : []);
  return (
    <ReportPage
      title="Net worth change"
      meta={periodText(period.start, period.end)}
      tools={<PeriodPicker period={period} onChange={setPeriod} />}
      figures={
        q.data && (
          <>
            <Figure className="small" label={`Net worth ${date(q.data.start)}`} value={money(q.data.start_net_worth)} />
            <Figure className="small" label={`Net worth ${date(q.data.end)}`} value={money(q.data.end_net_worth)} />
            <Figure className="small" label="Change" value={<span className={negative(q.data.change)}>{money(q.data.change)}</span>} />
          </>
        )
      }
    >
      {q.isLoading ? (
        <Loading text="Loading the net worth change…" />
      ) : q.error ? (
        <Problem title="Unable to load the net worth change" message={q.error.message} />
      ) : (
        <Section
          title="What changed net worth"
          meta="Largest first; the parts add up to the change"
          flush
          className={q.isPlaceholderData ? "is-stale" : ""}
        >
          {q.data!.parts.length === 0 ? (
            <Empty>No change in this period.</Empty>
          ) : (
            <div className="table-scroll">
              <table className="data-table report-table nw-table">
                <thead>
                  <tr>
                    <th>Part</th>
                    <th className="num">Change</th>
                  </tr>
                </thead>
                <tbody>
                  {q.data!.parts.map((p) => (
                    <PartRows
                      key={p.id}
                      book={book}
                      part={p}
                      start={period.start}
                      end={period.end}
                      open={open.has(p.id)}
                      onToggle={() => toggle(p.id)}
                      anchor={p.id === wanted}
                    />
                  ))}
                  <tr className="nw-total">
                    <td>Change in net worth</td>
                    <Amount value={q.data!.change} strong />
                  </tr>
                </tbody>
              </table>
            </div>
          )}
        </Section>
      )}
    </ReportPage>
  );
}
