// Account page: holdings on the as-of day, the account's value by month and its register. Works for single
// accounts and roll-ups (Crypto Wallets, whose wallets each have their own page and register).
import { Fragment, useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { ApiError, date, decimal, money } from "../api";
import { useAccountSnapshot } from "../books/api";
import { Addresses } from "../crypto/Addresses";
import { chainName } from "../crypto/chains";
import { bookPath } from "../books/BookContext";
import { ColumnChart } from "../charts/ColumnChart";
import { monthLabel, SERIES } from "../charts/scale";
import { Register } from "../register/Register";
import { Positions } from "./Positions";
import { EditableValue } from "./ValueEditor";
import { Empty, Figure, Loading, Page, Problem, Section } from "../ui/Layout";

const CLASS_NAMES: Record<string, string> = {
  cash: "Cash",
  stocks: "Stocks",
  crypto: "Crypto",
  startups: "Startups",
  art: "Art",
  gold: "Gold",
  property: "Property",
  real_estate: "Real estate",
  vehicles: "Vehicles",
  other_property: "Other property",
};
const RANGES = [
  ["1Y", 12],
  ["2Y", 24],
  ["5Y", 60],
  ["All", 0],
] as const;

export function AccountSnapshotPage() {
  const { book = "personal", accountId = "" } = useParams();
  const focus = useSearchParams()[0].get("entry");
  const snap = useAccountSnapshot(book, accountId);
  const [months, setMonths] = useState<number>(12);
  // chain rows start collapsed; each multi-chain holding opens on its own
  const [openChains, setOpenChains] = useState<Set<string>>(new Set());
  const toggleChains = (id: string) =>
    setOpenChains((open) => {
      const next = new Set(open);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  useEffect(() => {
    if (snap.data)
      document.title = `${snap.data.account.name} · FinSoft`;
  }, [snap.data]);
  if (snap.isLoading) return <Loading text="Loading the account…" />;
  if (snap.error) {
    const missing = snap.error instanceof ApiError && snap.error.status === 404;
    return (
      <Problem title={missing ? "Account not found" : "Unable to load this account"} message={snap.error.message}>
        <Link to={bookPath(book)}>Back to home</Link>
      </Problem>
    );
  }
  const s = snap.data!;
  const history = (months ? s.history.slice(-months) : s.history).map((h) => ({
    month: h.day.slice(0, 7),
    value: h.value,
  }));
  const anyBasis = s.holdings.some((h) => h.basis != null);
  const anyChain = s.holdings.some((h) => h.chains);
  const group = s.account.group === "banking" ? "Banking" : s.account.group === "investments" ? "Investments" : "Property";
  return (
    <Page
      eyebrow={
        <>
          {group} · {s.account.subgroup_name}
          {s.account.closed ? " · Closed" : ""}
        </>
      }
      title={s.account.name}
      meta={
        <>
          Snapshot on {date(s.as_of)}
          {s.members && <> · {s.members.length} wallets</>}
          {s.account.company_book && (
            <>
              {" "}
              · the company&apos;s net worth from its own book ·{" "}
              <Link to={bookPath(s.account.company_book)}>Open its book</Link>
            </>
          )}
          {s.account.addresses && s.account.addresses.length > 0 && <Addresses list={s.account.addresses} />}
        </>
      }
      aside={
        s.account.valuable ? (
          <EditableValue book={book} accountId={s.account.id} value={s.value} asOf={s.as_of} />
        ) : (
          <Figure label="Value" value={money(s.value)} />
        )
      }
    >
      <Section
        title="Value by month"
        meta={<>Month-end values{s.history.length ? ` since ${monthLabel(s.history[0].day.slice(0, 7))}` : ""}</>}
        tools={
          <div className="segmented" role="group" aria-label="Time range">
            {RANGES.map(([label, m]) => (
              <button
                key={label}
                aria-pressed={months === m}
                onClick={() => setMonths(m)}
              >
                {label}
              </button>
            ))}
          </div>
        }
      >
        {history.length ? (
          <ColumnChart
            rows={history}
            bars={[{ key: "value", name: "Value", color: SERIES[0] }]}
            layout="diverging"
            height={200}
            label={`${s.account.name} value by month`}
          />
        ) : (
          <Empty>No history for this account.</Empty>
        )}
      </Section>

      {s.positions && <Positions positions={s.positions} />}

      {!s.positions && (
      <Section title="Holdings" count={s.holdings.length} meta={<>Register through {date(s.data_through)}</>} flush>
        {s.holdings.length === 0 ? (
          <Empty>Nothing held on {date(s.as_of)}.</Empty>
        ) : (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Holding</th>
                  {anyChain && <th>Chain</th>}
                  <th>Class</th>
                  <th className="num">Quantity</th>
                  <th className="num">Price</th>
                  <th className="num">Value</th>
                  {anyBasis && <th className="num">Cost basis</th>}
                  {anyBasis && <th className="num">Gain</th>}
                  {anyBasis && <th className="num">% Gain</th>}
                  <th className="num">Share</th>
                </tr>
              </thead>
              <tbody>
                {s.holdings.map((h) => (
                  <Fragment key={h.asset_id}>
                    <tr
                      className={
                        h.chains &&
                        h.chains.length > 1 &&
                        openChains.has(h.asset_id)
                          ? "has-chains"
                          : ""
                      }
                    >
                      <td className="holding-name" title={[h.symbol, h.name].filter(Boolean).join(" · ")}>
                        <strong>{h.symbol ?? h.name}</strong>
                        {h.name && h.symbol && h.name !== h.symbol && (
                          <span className="muted"> {h.name}</span>
                        )}
                        {h.accounts && h.accounts.length > 0 && (
                          <small>
                            {h.accounts.length > 3
                              ? `${h.accounts.length} wallets`
                              : h.accounts.join(", ")}
                          </small>
                        )}
                      </td>
                      {anyChain && (
                        <td>
                          {!h.chains ? (
                            "—"
                          ) : h.chains.length === 1 ? (
                            chainName(h.chains[0].chain)
                          ) : (
                            <button
                              className="chain-toggle"
                              aria-expanded={openChains.has(h.asset_id)}
                              onClick={() => toggleChains(h.asset_id)}
                            >
                              <span className="caret" />
                              {h.chains.length} chains
                            </button>
                          )}
                        </td>
                      )}
                      <td>{CLASS_NAMES[h.asset_class] ?? h.asset_class}</td>
                      <td className="num">
                        {h.kind === "cash"
                          ? money(h.units)
                          : decimal(h.units, 8)}
                      </td>
                      <td className="num">
                        {h.kind === "cash" ? (
                          "—"
                        ) : h.price == null ? (
                          <span className="muted">No price</span>
                        ) : (
                          <>
                            {money(
                              h.price,
                              h.price && Number(h.price) < 1 ? 6 : 2,
                            )}
                            <small title={h.price_source ?? ""}>{date(h.price_day)}</small>
                          </>
                        )}
                      </td>
                      <td className="num">
                        {h.value == null ? (
                          <span className="muted">—</span>
                        ) : (
                          money(h.value)
                        )}
                      </td>
                      {anyBasis && (
                        <td className="num">
                          {h.basis == null ? (
                            <span className="muted">—</span>
                          ) : (
                            money(h.basis)
                          )}
                        </td>
                      )}
                      {anyBasis && (
                        <td
                          className={`num ${h.gain && h.gain.startsWith("-") ? "neg" : ""}`}
                        >
                          {h.gain == null ? (
                            <span className="muted">—</span>
                          ) : (
                            money(h.gain)
                          )}
                        </td>
                      )}
                      {anyBasis && (
                        <td
                          className={`num ${h.gain_pct && h.gain_pct.startsWith("-") ? "neg" : ""}`}
                          title={h.gain_pct == null ? undefined : `${h.gain_pct}% of cost basis`}
                        >
                          {h.gain_pct == null ? (
                            <span className="muted">—</span>
                          ) : (
                            `${/^[1-9]|^0\.\d*[1-9]/.test(h.gain_pct) ? "+" : ""}${decimal(h.gain_pct, 1, true)}%`
                          )}
                        </td>
                      )}
                      <td className="num muted">
                        {h.share ? `${h.share}%` : "—"}
                      </td>
                    </tr>
                    {h.chains &&
                      h.chains.length > 1 &&
                      openChains.has(h.asset_id) &&
                      h.chains.map((c) => (
                        <tr key={c.chain ?? "none"} className="chain-row">
                          <td>
                            <span className="muted">{h.symbol ?? h.name}</span>
                          </td>
                          <td>{chainName(c.chain)}</td>
                          <td />
                          <td className="num">{decimal(c.units, 8)}</td>
                          <td />
                          <td className="num">
                            {c.value == null ? (
                              <span className="muted">—</span>
                            ) : (
                              money(c.value)
                            )}
                          </td>
                          {anyBasis && <td />}
                          {anyBasis && <td />}
                          {anyBasis && <td />}
                          <td />
                        </tr>
                      ))}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
      )}

      {s.members && (
        <Section title="Wallets" count={s.members.length} meta="Self-custody wallets" flush>
          <div className="table-scroll">
            <table className="data-table compact wallets-table">
              <thead>
                <tr>
                  <th>Wallet</th>
                  <th>Public address</th>
                  <th className="num">Balance</th>
                </tr>
              </thead>
              <tbody>
                {s.members.map((m) => (
                  <tr key={m.id}>
                    <td>
                      <Link
                        to={bookPath(
                          book,
                          `/accounts/${encodeURIComponent(m.id)}`,
                        )}
                      >
                        {m.name}
                      </Link>
                    </td>
                    <td>
                      <Addresses list={m.addresses} />
                    </td>
                    <td className="num">{money(m.balance)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>
      )}

      {s.account.register && <Register accountId={s.account.id} focus={focus} />}
    </Page>
  );
}
