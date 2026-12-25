// Capital gains for a period (default: year to date): short-term, long-term and basis unknown, each by asset (largest
// gain or loss first), then by sale (oldest first) — a sale opens to the lots it used and its date opens the register —
// and what the ledger's gain accounts hold that the lots do not explain. Retirement accounts are left out unless the
// toggle includes them (?retirement=1).
import { Fragment } from "react";
import { Link, useSearchParams } from "react-router";
import { date, decimal, money } from "../api";
import { bookPath } from "../books/BookContext";
import { Empty, Figure, Loading, Problem, Section } from "../ui/Layout";
import { type CapitalGains, type GainAsset, type GainSale, useCapitalGains } from "./api";
import { negative, PeriodPicker, periodText, ReportPage, Toggle, useOpenSet } from "./parts";
import { usePeriod } from "./period";

const Money = ({ value, strong = false }: { value: string | null; strong?: boolean }) => (
  <td className={`num ${negative(value)}`} title={value ?? "Unknown"}>
    {value == null ? <span className="muted">Unknown</span> : strong ? <strong>{money(value)}</strong> : money(value)}
  </td>
);
const Quantity = ({ value }: { value: string }) => (
  <td className="num" title={value}>
    {decimal(value, 8)}
  </td>
);

function SaleRows({ book, sale, open, toggle }: { book: string; sale: GainSale; open: boolean; toggle: () => void }) {
  const register = bookPath(book, `/accounts/${encodeURIComponent(sale.account_id)}?entry=${encodeURIComponent(sale.entry_id)}`);
  return (
    <>
      <tr className="drill-row drill-1">
        <td>
          <Toggle open={open} onClick={toggle}>
            <span className="tx-date">{date(sale.date)}</span>
            <span className="tx-detail muted">
              {[sale.account, sale.retirement ? "retirement" : null, sale.kind, sale.payee].filter(Boolean).join(" · ")}
              {sale.lots.length > 1 && ` · ${sale.lots.length} lots`}
            </span>
          </Toggle>
          <Link to={register} className="row-link" title="Open in the register">
            Register
          </Link>
        </td>
        <Quantity value={sale.quantity} />
        <Money value={sale.proceeds} />
        <Money value={sale.cost} />
        <Money value={sale.gain} />
      </tr>
      {open &&
        sale.lots.map((l, i) => (
          <tr key={i} className="drill-row drill-2 drill-tx">
            <td>
              <span className="muted">Acquired</span> <span className="tx-date">{date(l.acquired_on)}</span>
            </td>
            <Quantity value={l.quantity} />
            <Money value={l.proceeds} />
            <Money value={l.cost} />
            <Money value={l.gain} />
          </tr>
        ))}
    </>
  );
}

function AssetRows({ book, asset }: { book: string; asset: GainAsset }) {
  const [open, toggle] = useOpenSet();
  const id = `asset:${asset.id}`;
  return (
    <>
      <tr className={open.has(id) ? "is-open" : ""}>
        <td>
          <Toggle open={open.has(id)} onClick={() => toggle(id)}>
            {asset.name}
            <span className="muted small">
              {" "}
              · {asset.sales.length} {asset.sales.length === 1 ? "sale" : "sales"}
              {asset.unknown > 0 && `, ${asset.unknown} with unknown cost or proceeds`}
            </span>
          </Toggle>
        </td>
        <Quantity value={asset.quantity} />
        <Money value={asset.proceeds} />
        <Money value={asset.cost} />
        <Money value={asset.gain} strong />
      </tr>
      {open.has(id) &&
        asset.sales.map((s) => (
          <SaleRows key={s.entry_id} book={book} sale={s} open={open.has(s.entry_id)} toggle={() => toggle(s.entry_id)} />
        ))}
    </>
  );
}

function TermSection({ book, section, data }: { book: string; section: CapitalGains["sections"][number]; data: CapitalGains }) {
  const rest = data.not_itemized.filter((n) => n.section === section.id);
  return (
    <Section
      title={section.name}
      count={section.assets.length || undefined}
      flush
      meta={
        <>
          Gain or loss <strong className={`card-figure ${negative(section.total)}`}>{money(section.total)}</strong>
        </>
      }
    >
      <div className="table-scroll">
        <table className="data-table report-table gains-table">
          <thead>
            <tr>
              <th>Asset · sold</th>
              <th className="num">Quantity</th>
              <th className="num">Proceeds</th>
              <th className="num">Cost basis</th>
              <th className="num">Gain or loss</th>
            </tr>
          </thead>
          <tbody>
            {section.assets.map((a) => (
              <AssetRows key={a.id} book={book} asset={a} />
            ))}
            {rest.map((n) => (
              <NotItemizedRows key={n.account_id} row={n} />
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function NotItemizedRows({ row }: { row: CapitalGains["not_itemized"][number] }) {
  const [open, toggle] = useOpenSet();
  return (
    <>
      <tr>
        <td>
          <Toggle open={open.has("x")} onClick={() => toggle("x")}>
            <span title="What the ledger's gain account holds that FinSoft's lot records do not explain: gains recorded as totals before FinSoft kept lots, or posted on their own">
              Not itemized by lot
            </span>
            <span className="muted small"> · {row.name}</span>
          </Toggle>
        </td>
        <td />
        <td />
        <td />
        <Money value={row.amount} strong />
      </tr>
      {open.has("x") &&
        row.items.map((i) => (
          <tr key={i.entry_id} className="drill-row drill-1 drill-tx">
            <td>
              <span className="tx-date">{date(i.date)}</span>
              <span className="tx-detail muted">{[i.payee, i.memo].filter(Boolean).join(" · ")}</span>
            </td>
            <td />
            <td />
            <td />
            <Money value={i.amount} />
          </tr>
        ))}
    </>
  );
}

export function CapitalGainsReport({ book }: { book: string }) {
  const [period, setPeriod] = usePeriod("ytd");
  const [params, setParams] = useSearchParams();
  const retirement = params.get("retirement") === "1";
  const q = useCapitalGains(book, period.start, period.end, retirement);
  const data = q.data;
  const setRetirement = (on: boolean) => {
    const p = new URLSearchParams(params);
    if (on) p.set("retirement", "1");
    else p.delete("retirement");
    setParams(p, { replace: true });
  };
  const retired = data?.not_itemized.filter((n) => n.section === "retirement") ?? [];
  return (
    <ReportPage
      title="Capital gains"
      meta={`${periodText(period.start, period.end)} · ${retirement ? "including" : "excluding"} retirement accounts`}
      tools={
        <>
          <PeriodPicker period={period} onChange={setPeriod} />
          <label className="switch-field">
            <input type="checkbox" checked={retirement} onChange={(e) => setRetirement(e.target.checked)} />
            <span>Include retirement accounts</span>
          </label>
        </>
      }
      figures={
        data && (
          <>
            <Figure className="small" label="Short-term" value={<span className={negative(data.summary.short)}>{money(data.summary.short)}</span>} />
            <Figure className="small" label="Long-term" value={<span className={negative(data.summary.long)}>{money(data.summary.long)}</span>} />
            <Figure className="small" label="Total" value={<span className={negative(data.summary.total)}>{money(data.summary.total)}</span>} />
          </>
        )
      }
    >
      {q.isLoading ? (
        <Loading text="Loading capital gains…" />
      ) : q.error ? (
        <Problem title="Unable to load capital gains" message={q.error.message} />
      ) : data!.sections.length === 0 && retired.length === 0 ? (
        <Empty>No gains or losses in this period.</Empty>
      ) : (
        <div className={q.isPlaceholderData ? "is-stale" : ""}>
          {data!.sections.map((s) => (
            <TermSection key={s.id} book={book} section={s} data={data!} />
          ))}
          {retired.length > 0 && (
            <Section title="Retirement accounts" flush meta="Not itemized by lot">
              <div className="table-scroll">
                <table className="data-table report-table gains-table">
                  <tbody>
                    {retired.map((n) => (
                      <Fragment key={n.account_id}>
                        <NotItemizedRows row={n} />
                      </Fragment>
                    ))}
                  </tbody>
                </table>
              </div>
            </Section>
          )}
          {!retirement && data!.has_retirement && (
            <p className="muted small report-note">Retirement accounts also sold in this period; include them with the toggle above.</p>
          )}
        </div>
      )}
    </ReportPage>
  );
}
