// A financial statement laid out like an accountant's: the company, the statement and its date under one another, then
// one column of amounts — shaded section bands, headings indented by level, accounts, "Total …" lines with a rule above
// them, and shaded subtotal lines (Gross Profit, Net Income). P&L accounts open to their payees and transactions;
// balance sheet accounts with a register link to it.
import { Fragment, type ReactNode } from "react";
import { Link } from "react-router";
import { money } from "../api";
import { bookPath } from "../books/BookContext";
import type { StatementRow } from "./api";
import { GroupRows, negative, Toggle, useOpenSet } from "./parts";

export type Line =
  | { kind: "band"; key: string; label: string }
  | { kind: "heading"; key: string; label: string; depth: number }
  | { kind: "account"; key: string; row: StatementRow; depth: number }
  | { kind: "total"; key: string; label: string; amount: string; depth: number }
  | { kind: "subtotal"; key: string; label: string; amount: string };

/** An account and the accounts under it: the parent (with its own amount, if any), its children, and "Total for …" */
export function accountLines(row: StatementRow, depth: number, key: string): Line[] {
  if (!row.children?.length) return [{ kind: "account", key: `${key}/${row.id}`, row, depth }];
  const lines: Line[] = [
    row.own != null
      ? { kind: "account", key: `${key}/${row.id}`, row: { ...row, amount: row.own, accounts: [row.id], children: undefined }, depth }
      : { kind: "heading", key: `${key}/${row.id}`, label: row.name, depth },
  ];
  for (const c of row.children) lines.push(...accountLines(c, depth + 1, `${key}/${row.id}`));
  lines.push({ kind: "total", key: `${key}/${row.id}/total`, label: `Total for ${row.name}`, amount: row.amount, depth });
  return lines;
}

const Amount = ({ value }: { value: string }) => (
  <td className={`num ${negative(value)}`} title={value}>
    {money(value)}
  </td>
);

export function Statement({
  book,
  company,
  title,
  when,
  column,
  lines,
  drill,
}: {
  book: string;
  company: string;
  title: string;
  when: string;
  column: string;
  lines: Line[];
  /** Accounts open to payees and transactions in this period */
  drill?: { start: string; end: string };
}) {
  const [open, toggle] = useOpenSet();
  const name = (row: StatementRow): ReactNode => {
    const label = (
      <>
        {row.computed ? <span className="computed">{row.name}</span> : row.name}
        {row.inactive && <span className="muted small"> · inactive</span>}
      </>
    );
    if (drill && row.accounts.length) return null;
    if (row.financial) return <Link to={bookPath(book, `/accounts/${encodeURIComponent(row.id)}`)}>{label}</Link>;
    return label;
  };
  return (
    <section className="card statement" aria-label={title}>
      <header className="statement-title">
        <h2>{company}</h2>
        <div>{title}</div>
        <div className="muted">{when}</div>
      </header>
      <div className="table-scroll">
        <table className="data-table statement-table">
          <thead>
            <tr>
              <th />
              <th className="num">{column}</th>
            </tr>
          </thead>
          <tbody>
            {lines.map((l) => {
              switch (l.kind) {
                case "band":
                  return (
                    <tr key={l.key} className="st-band">
                      <td colSpan={2}>{l.label}</td>
                    </tr>
                  );
                case "heading":
                  return (
                    <tr key={l.key} className={`st-heading depth-${l.depth}`}>
                      <td colSpan={2}>{l.label}</td>
                    </tr>
                  );
                case "total":
                  return (
                    <tr key={l.key} className={`st-total depth-${l.depth}`}>
                      <td>{l.label}</td>
                      <Amount value={l.amount} />
                    </tr>
                  );
                case "subtotal":
                  return (
                    <tr key={l.key} className="st-subtotal">
                      <td>{l.label}</td>
                      <Amount value={l.amount} />
                    </tr>
                  );
                default: {
                  const plain = name(l.row);
                  return (
                    <Fragment key={l.key}>
                      <tr className={`st-account depth-${l.depth}`}>
                        <td>
                          {plain ?? (
                            <Toggle open={open.has(l.key)} onClick={() => toggle(l.key)}>
                              {l.row.name}
                            </Toggle>
                          )}
                        </td>
                        <Amount value={l.row.amount} />
                      </tr>
                      {drill && open.has(l.key) && (
                        <GroupRows book={book} accounts={l.row.accounts} start={drill.start} end={drill.end} depth={l.depth + 1} />
                      )}
                    </Fragment>
                  );
                }
              }
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
