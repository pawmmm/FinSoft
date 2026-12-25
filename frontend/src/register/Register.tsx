// An account's register, shown on its account page: every entry from the ledger, newest first, with its category or
// transfer, chain and amounts. More entries load as the list scrolls into view.
import { useEffect, useRef, useState } from "react";
import { Navigate, useParams } from "react-router";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { date, decimal, get, money } from "../api";
import { chainName } from "../crypto/chains";
import { LotPanel } from "./LotPanel";
import { ChangeCounter } from "./ChangeCounter";
import { EditText } from "../edit/EditText";
import { localWrite } from "../local-write";
import { Empty, Section } from "../ui/Layout";
import { bookPath } from "../books/BookContext";

type LedgerAccount = {
  id: string;
  name: string;
  owner_id: string;
  kind: string;
};
type Leg = {
  id: string;
  asset_id: string;
  symbol: string | null;
  asset_name: string | null;
  decimals: number | null;
  quantity: string | null;
  amount_usd: string | null;
  role: string;
  category: string | null;
  transfer_account: string | null;
  parts?: { line_id: string; category: string | null; transfer_account: string | null; amount: string }[];
  investment_action: string | null;
  memo: string | null;
  cleared: string | null;
  network?: string | null;
};
type LedgerTransaction = {
  id: string;
  occurred_on: string;
  occurred_at: string | null;
  kind: string;
  payee: string | null;
  memo: string | null;
  description?: string | null;
  number: string | null;
  tx_hash: string | null;
  note: string | null;
  lots?: number;
  editable?: boolean;
  filed?: boolean;
  legs: Leg[];
};
type TransactionsPage = {
  account: LedgerAccount;
  total: number;
  page: number;
  page_size: number;
  /** The entry the page was asked for, when it is on it */
  focus?: string | null;
  transactions: LedgerTransaction[];
};

function symbol(leg: Leg) {
  return leg.symbol ?? leg.asset_name ?? (leg.asset_id.length > 16 ? leg.asset_id.slice(0, 14) + "…" : leg.asset_id);
}

function units(leg: Leg) {
  if (leg.quantity == null) return "";
  if (leg.decimals != null && /^-?\d+$/.test(leg.quantity)) {
    const neg = leg.quantity.startsWith("-");
    const digits = (neg ? leg.quantity.slice(1) : leg.quantity).padStart(leg.decimals + 1, "0");
    const whole = digits.slice(0, digits.length - leg.decimals);
    const frac = digits.slice(digits.length - leg.decimals).replace(/0+$/, "");
    return decimal(`${neg ? "-" : ""}${whole}${frac ? "." + frac : ""}`, leg.decimals);
  }
  return decimal(leg.quantity);
}

/** The old register address opens the account page, where the register now lives. */
export function RegisterRedirect() {
  const { book = "personal", accountId = "" } = useParams();
  return <Navigate to={bookPath(book, `/accounts/${encodeURIComponent(accountId)}`)} replace />;
}

/** ``focus``: an entry to open the register at (from a report); its page loads first, newer pages above it on request,
 * and the entry is highlighted. */
export function Register({ accountId, focus }: { accountId: string; focus?: string | null }) {
  const { book = "personal" } = useParams();
  const payees = useQuery({   // the book's payees, suggested while a description is typed
    queryKey: ["payees", book],
    queryFn: () => get<{ payees: { id: string; name: string }[] }>(`/payees?book=${encodeURIComponent(book)}&limit=1000`),
    staleTime: 60_000,
  });
  const [openLots, setOpenLots] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const at = search ? null : (focus ?? null);
  const q = useInfiniteQuery({
    queryKey: ["ledger-transactions", accountId, search, at],
    // page 0: the page holding the focused entry, whichever it is
    initialPageParam: at ? 0 : 1,
    queryFn: ({ pageParam }) =>
      get<TransactionsPage>(
        `/ledger/accounts/${encodeURIComponent(accountId)}/transactions?${new URLSearchParams({
          page: String(pageParam || 1),
          ...(search && { search }),
          ...(pageParam === 0 && at && { entry: at }),
        })}`,
      ),
    getNextPageParam: (last) => (last.page * last.page_size < last.total ? last.page + 1 : undefined),
    getPreviousPageParam: (first) => (first.page > 1 ? first.page - 1 : undefined),
  });
  const focused = useRef<HTMLTableRowElement>(null);
  const found = q.data?.pages.find((p) => p.focus)?.focus ?? null;
  useEffect(() => {
    if (found) focused.current?.scrollIntoView({ block: "center" });
  }, [found]);
  const more = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = q;
  useEffect(() => {
    const el = more.current;
    if (!el || !hasNextPage) return;
    const watch = new IntersectionObserver(
      (seen) => {
        if (seen[0].isIntersecting && !isFetchingNextPage) void fetchNextPage();
      },
      { rootMargin: "600px" },
    );
    watch.observe(el);
    return () => watch.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);
  const pages = q.data?.pages ?? [];
  const account = pages[0]?.account;
  const total = pages[0]?.total ?? 0;
  const rows = pages.flatMap((p) => p.transactions);
  const anyChain = rows.some((t) => t.legs.some((l) => l.network));
  const anyLots = rows.some((t) => !!t.lots);
  const anyQuantity = rows.some((t) => t.legs.some((l) => l.asset_id !== "USD" && l.quantity != null));
  return (
    <Section
      title="Register"
      count={q.data ? total : undefined}
      meta={search ? `Matching “${search}”` : found ? "Newest first · opened at the highlighted entry" : "Newest first"}
      flush
      className="register"
      tools={
        <label className="search">
          <input
            aria-label="Search entries"
            placeholder="Search payee, memo or category…"
            onKeyDown={(e) => {
              if (e.key === "Enter") setSearch((e.target as HTMLInputElement).value.trim());
            }}
          />
        </label>
      }
    >
      {q.isLoading ? (
        <Empty>
          <span className="spinner" /> Loading the register…
        </Empty>
      ) : q.error ? (
        <Empty>{(q.error as Error).message}</Empty>
      ) : !account || rows.length === 0 ? (
        <Empty>{search ? "No entries match." : "No entries yet."}</Empty>
      ) : (
        <>
          {q.hasPreviousPage && (
            <div className="register-more">
              {q.isFetchingPreviousPage ? (
                <>
                  <span className="spinner" /> Loading newer entries…
                </>
              ) : (
                <button type="button" className="link-button" onClick={() => void q.fetchPreviousPage()}>
                  Show newer entries
                </button>
              )}
            </div>
          )}
          <div className="table-scroll">
            <datalist id="register-payees">
              {(payees.data?.payees ?? []).map((p) => (
                <option key={p.id} value={p.name} />
              ))}
            </datalist>
            <table className="register-table">
              <colgroup>
                <col className="r-date" />
                <col className="r-desc" />
                <col className="r-memo" />
                <col className="r-cat" />
                {anyChain && <col className="r-chain" />}
                {anyQuantity && <col className="r-qty" />}
                <col className="r-amount" />
                {anyLots && <col className="r-lots" />}
              </colgroup>
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Description</th>
                  <th>Memo</th>
                  <th>Category or transfer</th>
                  {anyChain && <th>Chain</th>}
                  {anyQuantity && <th className="numeric">Quantity</th>}
                  <th className="numeric">Amount</th>
                  {anyLots && <th aria-label="Lots" />}
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => {
                  const parts = t.legs.flatMap((l) => l.parts ?? []);
                  const total = t.legs.reduce((sum, l) => (l.amount_usd == null ? sum : sum + Number(l.amount_usd)), 0);
                  const anyAmount = t.legs.some((l) => l.amount_usd != null);
                  const quantities = t.legs.filter((l) => l.asset_id !== "USD" && l.quantity != null);
                  const chains = [...new Set(t.legs.map((l) => l.network).filter(Boolean))] as string[];
                  const actions = t.legs.filter((l) => l.investment_action).map((l) => `${l.investment_action} ${l.symbol ?? l.asset_name ?? ""}`.trim());
                  const counters = [
                    ...new Set(
                      t.legs.map((l) => (l.transfer_account ? `Transfer: ${l.transfer_account}` : (l.category ?? (l.role === "fee" ? "Fee" : "")))).filter(Boolean),
                    ),
                  ];
                  return [
                    <tr
                      key={t.id}
                      ref={t.id === found ? focused : undefined}
                      className={`${t.filed ? "filed" : ""} ${t.id === found ? "focused" : ""}`}
                    >
                      <td>
                        {date(t.occurred_on)}
                      </td>
                      <td title={t.tx_hash ?? undefined}>
                        <EditText
                          value={t.payee ?? ""}
                          label="Description"
                          placeholder={t.kind}
                          list="register-payees"
                          onSave={(payee) => localWrite(`/api/v1/ledger/entries/${encodeURIComponent(t.id)}/text`, { payee }, "PUT")}
                        />
                        {t.description && t.description.toLowerCase() !== (t.payee ?? "").toLowerCase() && (
                          <small className="muted r-wording" title="The bank's own wording, kept as it came">
                            {t.description}
                          </small>
                        )}
                        {actions.length > 0 && <span className="muted r-action">{actions.join(", ")}</span>}
                      </td>
                      <td>
                        <EditText
                          value={t.memo ?? ""}
                          label="Memo"
                          placeholder="Add memo"
                          maxLength={500}
                          className="r-memo-value"
                          onSave={(memo) => localWrite(`/api/v1/ledger/entries/${encodeURIComponent(t.id)}/text`, { memo }, "PUT")}
                        />
                      </td>
                      <td className="r-parts">
                        {parts.length > 0
                          ? parts.map((p) => (
                              <ChangeCounter
                                key={p.line_id}
                                entryId={t.id}
                                lineId={p.line_id}
                                accountId={account.id}
                                ownerId={account.owner_id}
                                text={p.transfer_account ? `Transfer: ${p.transfer_account}` : (p.category ?? "")}
                                amount={parts.length > 1 ? money(p.amount) : undefined}
                              />
                            ))
                          : <span className="r-fixed" title={counters.join(", ")}>{counters.join(", ")}</span>}
                      </td>
                      {anyChain && <td>{chains.map(chainName).join(", ")}</td>}
                      {anyQuantity && (
                        <td className="numeric" title={quantities.map((l) => `${units(l)} ${symbol(l)}`).join(", ")}>
                          {quantities.map((l) => `${units(l)} ${symbol(l)}`).join(", ")}
                        </td>
                      )}
                      <td className="numeric">
                        <span className={total < 0 ? "negative" : ""}>{anyAmount ? money(total.toFixed(2)) : ""}</span>
                      </td>
                      {anyLots && (
                        <td className="r-lots">
                          {!!t.lots && (
                            <button
                              type="button"
                              className="lot-pill"
                              aria-expanded={openLots === t.id}
                              aria-label={`Lots used on ${date(t.occurred_on)}`}
                              title="Lots this transaction used"
                              onClick={() => setOpenLots(openLots === t.id ? null : t.id)}
                            >
                              Lots {openLots === t.id ? "▾" : "▸"}
                            </button>
                          )}
                        </td>
                      )}
                    </tr>,
                    openLots === t.id ? (
                      <tr key={`${t.id}-lots`} className="lots-row">
                        <td colSpan={5 + (anyChain ? 1 : 0) + (anyQuantity ? 1 : 0) + (anyLots ? 1 : 0)}>
                          <LotPanel entryId={t.id} onReplaced={setOpenLots} />
                        </td>
                      </tr>
                    ) : null,
                  ];
                })}
              </tbody>
            </table>
          </div>
          <div ref={more} className="register-more" aria-live="polite">
            {isFetchingNextPage ? (
              <>
                <span className="spinner" /> Loading more…
              </>
            ) : hasNextPage ? (
              <button type="button" className="link-button" onClick={() => void fetchNextPage()}>
                Load more
              </button>
            ) : rows.length > 100 ? (
              <span className="muted">All {total} entries shown</span>
            ) : null}
          </div>
        </>
      )}
    </Section>
  );
}
