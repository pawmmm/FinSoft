// Private investments of an account (startups, funds): what was put in and received back, the value in force with
// how it was reached, every valuation, and the value at each year end.
import { Fragment, useState } from "react";
import { date, money } from "../api";
import type { AccountPositions } from "../books/api";
import { Empty, Section } from "../ui/Layout";

const METHOD: Record<string, string> = {
  cost: "At cost",
  round: "Priced round",
  exit: "Exit",
  fold: "Shut down",
  update: "Investor update",
  platform: "Platform estimate",
  judgement: "Judgement",
  year_end: "Year-end value",
};
const STATUS: Record<string, string> = {
  active: "Active",
  acquired: "Acquired",
  folded: "Folded",
  ipo: "IPO",
  exited: "Exited",
};

export function Positions({ positions }: { positions: AccountPositions }) {
  const [show, setShow] = useState<"active" | "all">("active");
  const [open, setOpen] = useState<string | null>(null);
  const [years, setYears] = useState(false);
  const rows = positions.rows.filter((r) => show === "all" || r.status === "active");
  const holders = positions.rows.some((r) => r.holder);
  return (
    <>
      <Section
        title="Investments"
        count={rows.length}
        meta={
          <>
            Invested {money(positions.totals.invested)} · received {money(positions.totals.distributions)} · worth{" "}
            {money(positions.totals.value)}
          </>
        }
        tools={
          <div className="segmented" role="tablist" aria-label="Which investments">
            {(["active", "all"] as const).map((v) => (
              <button key={v} role="tab" aria-selected={show === v} aria-pressed={show === v} onClick={() => setShow(v)}>
                {v === "active" ? "Active" : "All"}
              </button>
            ))}
          </div>
        }
        flush
      >
        {rows.length === 0 ? (
          <Empty>No investments to show.</Empty>
        ) : (
          <div className="table-scroll">
            <table className="data-table compact positions-table">
              <thead>
                <tr>
                  <th>Investment</th>
                  {holders && <th>Investor</th>}
                  <th>Invested on</th>
                  <th>Status</th>
                  <th className="num">Invested</th>
                  <th className="num">Received</th>
                  <th className="num">Value</th>
                  <th className="num">Multiple</th>
                  <th>Valued</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <Fragment key={r.id}>
                    <tr>
                      <td>
                        <button className="chain-toggle" aria-expanded={open === r.id} onClick={() => setOpen(open === r.id ? null : r.id)}>
                          <strong>{r.name}</strong>
                        </button>
                        <small>
                          {[r.name_at_investment && r.name_at_investment !== r.name ? `was ${r.name_at_investment}` : null, r.vehicle]
                            .filter(Boolean)
                            .join(" · ")}
                        </small>
                      </td>
                      {holders && <td>{r.holder ?? "—"}</td>}
                      <td>{date(r.invested_on)}</td>
                      <td>
                        {STATUS[r.status] ?? r.status}
                        {r.exited_on && <small>{date(r.exited_on)}</small>}
                      </td>
                      <td className="num">{money(r.invested)}</td>
                      <td className="num">{money(r.distributions)}</td>
                      <td className="num">{money(r.value)}</td>
                      <td className="num">{r.multiple ? `${r.multiple}×` : "—"}</td>
                      <td title={r.mark?.rationale ?? undefined}>
                        {r.mark ? (
                          <>
                            {METHOD[r.mark.method] ?? r.mark.method}
                            <small>{date(r.mark.as_of)}</small>
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                    {open === r.id && (
                      <tr className="position-marks">
                        <td colSpan={holders ? 9 : 8}>
                          {r.marks.length === 0 ? (
                            <p className="muted">No valuations recorded: held at cost.</p>
                          ) : (
                            <table className="data-table compact">
                              <thead>
                                <tr>
                                  <th>From</th>
                                  <th className="num">Value</th>
                                  <th>How</th>
                                  <th>Why</th>
                                </tr>
                              </thead>
                              <tbody>
                                {r.marks.map((m, i) => (
                                  <tr key={i}>
                                    <td>{date(m.as_of)}</td>
                                    <td className="num">{money(m.value)}</td>
                                    <td>{METHOD[m.method] ?? m.method}</td>
                                    <td>
                                      {m.rationale ?? "—"}
                                      {m.source && <small>{m.source}</small>}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          )}
                          {r.details?.notes ? <p className="muted">{String(r.details.notes)}</p> : null}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      {positions.years.length > 0 && (
        <Section
          title="Values at year end"
          meta="Each investment's value on December 31"
          tools={
            <button className="link-button" aria-expanded={years} onClick={() => setYears(!years)}>
              {years ? "Hide investments" : "Show investments"}
            </button>
          }
          flush
        >
          <div className="table-scroll">
            <table className="data-table compact">
              <thead>
                <tr>
                  <th>Investment</th>
                  {positions.years.map((y) => (
                    <th key={y} className="num">
                      {y}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {years &&
                  positions.rows
                    .filter((r) => positions.years.some((y) => r.year_ends[y] != null && r.year_ends[y] !== "0.00"))
                    .map((r) => (
                      <tr key={r.id}>
                        <td>{r.name}</td>
                        {positions.years.map((y) => (
                          <td key={y} className="num">
                            {r.year_ends[y] == null ? "" : money(r.year_ends[y])}
                          </td>
                        ))}
                      </tr>
                    ))}
                <tr className="total-row">
                  <td>
                    <strong>Total</strong>
                  </td>
                  {positions.years.map((y) => (
                    <td key={y} className="num">
                      <strong>{money(positions.totals.year_ends[y])}</strong>
                    </td>
                  ))}
                </tr>
              </tbody>
            </table>
          </div>
        </Section>
      )}
    </>
  );
}
