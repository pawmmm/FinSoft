// Purchases of one book: itemised orders agents submitted (any merchant), each payment's match with a card
// transaction, and how the charge is filed — by its items' categories. Orders open to their items and payments.
import { Fragment, useState } from "react";
import { useParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { date, get, money } from "../api";
import { useBook } from "../books/BookContext";
import { Empty, Loading, Page, Problem, Section } from "../ui/Layout";

type Payment = {
  payment_ref: string;
  kind: "charge" | "refund";
  paid_on: string;
  amount: string;
  method: string;
  card_last4: string | null;
  status: string;
  reason: string | null;
  charge: { date: string; account: string | null; mask: string | null } | null;
  filed: { category: string; amount: string; memo: string | null }[];
};
type Purchase = {
  id: string;
  merchant: string;
  order_ref: string;
  ordered_on: string;
  total: string;
  tax: string;
  shipping: string;
  fees?: string;
  discount: string;
  url: string | null;
  status: "open" | "matched" | "partly_matched";
  revision: number;
  origin: string;
  items: { item_ref: string; name: string; quantity: string; amount: string; category: string | null }[];
  payments: Payment[];
};

const ORDER_STATUS: Record<Purchase["status"], string> = {
  open: "Waiting for its charge",
  matched: "Filed",
  partly_matched: "Partly filed",
};
// What an order waits for: the owner's answer, a choice between charges, a payment the agent did not send, or its charge.
function orderStatus(p: Purchase) {
  const banked0 = p.payments.filter((x) => x.method === "card" || x.method === "other");
  if (banked0.length && banked0.every((x) => x.status === "elsewhere")) return "Paid with a card from another book";
  if (p.status !== "open") return ORDER_STATUS[p.status];
  const banked = p.payments.filter((x) => x.method === "card" || x.method === "other");
  if (banked.some((x) => x.status === "asked")) return "Waiting for your answer";
  if (banked.some((x) => x.status === "ambiguous")) return "Several charges fit";
  return ORDER_STATUS.open;
}
const PAYMENT_STATUS: Record<string, string> = {
  unmatched: "No card transaction yet",
  matched: "Filed",
  asked: "On Questions",
  ambiguous: "Several transactions fit",
  not_banked: "Not through a bank",
  kept: "Not changed",
  elsewhere: "Paid with a card from another book",
};

function Detail({ p }: { p: Purchase }) {
  return (
    <div className="purchase-detail">
      <table className="data-table compact">
        <thead>
          <tr>
            <th>Item</th>
            <th className="num">Qty</th>
            <th className="num">Amount</th>
            <th>Category given</th>
          </tr>
        </thead>
        <tbody>
          {p.items.map((i) => (
            <tr key={i.item_ref}>
              <td>{i.name}</td>
              <td className="num">{i.quantity}</td>
              <td className="num">{money(i.amount)}</td>
              <td>{i.category ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted">
        Tax {money(p.tax)} · shipping {money(p.shipping)}
        {p.fees && Number(p.fees) !== 0 ? ` · fees ${money(p.fees)}` : ""} · discount {money(p.discount)}
        {p.revision > 1 ? ` · updated ${p.revision - 1}×` : ""} · from {p.origin.replace(/^mcp:/, "")}
      </p>
      <table className="data-table compact">
        <thead>
          <tr>
            <th>Payment</th>
            <th className="num">Amount</th>
            <th>Card transaction</th>
            <th>Filed as</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {p.payments.map((x) => (
            <tr key={x.payment_ref}>
              <td>
                {x.payment_ref === "expected:total"
                  ? `Charge of the total expected from ${date(x.paid_on)}`
                  : `${x.kind === "refund" ? "Refund" : x.method === "card" ? "Charge" : x.method.replace("_", " ")} ${date(x.paid_on)}`}
                {x.card_last4 && <small>card ••{x.card_last4}</small>}
              </td>
              <td className="num">{money(x.amount)}</td>
              <td>
                {x.charge ? (
                  <>
                    {date(x.charge.date)} · {x.charge.account}
                    {x.charge.mask && <small>••{x.charge.mask}</small>}
                  </>
                ) : (
                  "—"
                )}
              </td>
              <td>
                {x.filed.length
                  ? x.filed.map((f, i) => (
                      <div key={i}>
                        {f.category} {money(f.amount.replace(/^-/, ""))}
                        {f.memo && <small>{f.memo}</small>}
                      </div>
                    ))
                  : "—"}
              </td>
              <td>
                {PAYMENT_STATUS[x.status] ?? x.status}
                {x.reason && <small>{x.reason}</small>}
              </td>
            </tr>
          ))}
          {p.payments.length === 0 && (
            <tr>
              <td colSpan={5} className="muted">
                No payments listed with the order.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

export function PurchasesPage() {
  const { book = "personal" } = useParams();
  const bookName = useBook().book?.name;
  const [open, setOpen] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["purchases", book],
    queryFn: () => get<{ purchases: Purchase[] }>(`/purchases?book=${encodeURIComponent(book)}`),
  });
  if (q.isPending) return <Loading />;
  if (q.isError) return <Problem message={q.error.message} />;
  const rows = q.data.purchases;
  return (
    <Page eyebrow={bookName} title="Purchases" meta="Itemised orders from connected agents; each charge is filed by its items">
      <Section title="Orders" count={rows.length} flush>
        {rows.length === 0 ? (
          <Empty>No purchases yet. An agent connected to FinSoft (Apps) submits them.</Empty>
        ) : (
          <div className="table-scroll">
            <table className="data-table compact">
              <thead>
                <tr>
                  <th>Ordered</th>
                  <th>Merchant</th>
                  <th>Order</th>
                  <th className="num">Items</th>
                  <th className="num">Total</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => (
                  <Fragment key={p.id}>
                    <tr>
                      <td>{date(p.ordered_on)}</td>
                      <td>{p.merchant}</td>
                      <td>
                        <button className="chain-toggle" aria-expanded={open === p.id} onClick={() => setOpen(open === p.id ? null : p.id)}>
                          {p.order_ref}
                        </button>
                        {p.url && (
                          <a
                            href={p.url}
                            target="_blank"
                            rel="noreferrer noopener"
                            className="purchase-link"
                            title={`The order on ${p.merchant}'s site`}
                          >
                            {p.merchant} ↗
                          </a>
                        )}
                      </td>
                      <td className="num">{p.items.length}</td>
                      <td className="num">{money(p.total)}</td>
                      <td>{orderStatus(p)}</td>
                    </tr>
                    {open === p.id && (
                      <tr className="position-marks">
                        <td colSpan={6}>
                          <Detail p={p} />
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
    </Page>
  );
}
