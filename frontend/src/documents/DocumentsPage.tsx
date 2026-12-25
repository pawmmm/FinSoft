// Invoices (what this book billed others: money it is owed) or bills (what it was billed: money it owes). On a cash basis
// a document changes no balance or statement until it is paid; its payment is an entry that files the income or expense
// on the day the money moves. Documents open to their lines and payments.
import { Fragment, useState } from "react";
import { useParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { date, get, money } from "../api";
import { useBook } from "../books/BookContext";
import { Empty, Loading, Page, Problem, Section } from "../ui/Layout";

type Kind = "invoice" | "bill";
type Doc = {
  id: string;
  kind: Kind;
  number: string;
  counterparty: string;
  issued_on: string;
  due_on: string | null;
  memo: string | null;
  note: string | null;
  total: string;
  paid: string;
  balance: string;
  status: "open" | "partly_paid" | "paid" | "void";
  overdue: boolean;
  void_reason: string | null;
  origin: string;
  lines: { id: string; description: string; amount: string; account: string; paid: string }[];
  payments: { entry_id: string; paid_on: string; amount: string; how: "posted" | "linked"; entry_status: "posted" | "void" }[];
};

const STATUS: Record<Doc["status"], string> = {
  open: "Not paid",
  partly_paid: "Partly paid",
  paid: "Paid",
  void: "Void",
};
const WORDS: Record<Kind, { title: string; who: string; meta: string; none: string; owed: string }> = {
  invoice: {
    title: "Invoices",
    who: "Billed to",
    meta: "What this book billed others. Nothing is in the books until it is paid; then the income is recorded on the day paid",
    none: "No invoices yet. An agent connected to FinSoft (Apps) records them when you issue one.",
    owed: "owed to this book",
  },
  bill: {
    title: "Bills",
    who: "From",
    meta: "What this book was billed. Nothing is in the books until it is paid; then the expense is recorded on the day paid",
    none: "No bills yet. An agent connected to FinSoft (Apps) records them when one arrives.",
    owed: "owed by this book",
  },
};

function Detail({ d }: { d: Doc }) {
  return (
    <div className="purchase-detail">
      <table className="data-table compact">
        <thead>
          <tr>
            <th>Line</th>
            <th>Filed to when paid</th>
            <th className="num">Amount</th>
            <th className="num">Paid</th>
          </tr>
        </thead>
        <tbody>
          {d.lines.map((l) => (
            <tr key={l.id}>
              <td>{l.description}</td>
              <td>{l.account}</td>
              <td className="num" title={l.amount}>{money(l.amount)}</td>
              <td className="num" title={l.paid}>{money(l.paid)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {(d.memo || d.note || d.void_reason) && (
        <p className="muted">
          {[d.memo, d.note, d.void_reason && `Void: ${d.void_reason}`].filter(Boolean).join(" · ")}
        </p>
      )}
      <table className="data-table compact">
        <thead>
          <tr>
            <th>Payment</th>
            <th className="num">Amount</th>
            <th>Entry</th>
          </tr>
        </thead>
        <tbody>
          {d.payments.map((p) => (
            <tr key={p.entry_id}>
              <td>{date(p.paid_on)}</td>
              <td className="num" title={p.amount}>{money(p.amount)}</td>
              <td>
                {p.how === "posted" ? "Recorded with the payment" : "An entry already in the books"}
                {p.entry_status === "void" && <small>voided: does not count</small>}
              </td>
            </tr>
          ))}
          {d.payments.length === 0 && (
            <tr>
              <td colSpan={3} className="muted">
                Not paid yet: no entry in the books.
              </td>
            </tr>
          )}
        </tbody>
      </table>
      <p className="muted">Recorded by {d.origin.replace(/^mcp:/, "")}</p>
    </div>
  );
}

function Table({ docs, kind }: { docs: Doc[]; kind: Kind }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="table-scroll">
      <table className="data-table compact">
        <thead>
          <tr>
            <th>Issued</th>
            <th>Number</th>
            <th>{WORDS[kind].who}</th>
            <th>Due</th>
            <th className="num">Total</th>
            <th className="num">Still owed</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {docs.map((d) => (
            <Fragment key={d.id}>
              <tr>
                <td>{date(d.issued_on)}</td>
                <td>
                  <button className="chain-toggle" aria-expanded={open === d.id} onClick={() => setOpen(open === d.id ? null : d.id)}>
                    {d.number}
                  </button>
                </td>
                <td>{d.counterparty}</td>
                <td>{d.due_on ? date(d.due_on) : "—"}</td>
                <td className="num" title={d.total}>{money(d.total)}</td>
                <td className="num" title={d.balance}>{d.status === "void" ? "—" : money(d.balance)}</td>
                <td>
                  {STATUS[d.status]}
                  {d.overdue && <small>overdue</small>}
                </td>
              </tr>
              {open === d.id && (
                <tr className="position-marks">
                  <td colSpan={7}>
                    <Detail d={d} />
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function DocumentsPage({ kind }: { kind: Kind }) {
  const { book = "personal" } = useParams();
  const bookName = useBook().book?.name;
  const words = WORDS[kind];
  const q = useQuery({
    queryKey: ["documents", book, kind],
    queryFn: () => get<{ documents: Doc[] }>(`/documents?book=${encodeURIComponent(book)}&kind=${kind}`),
  });
  if (q.isPending) return <Loading />;
  if (q.isError) return <Problem message={q.error.message} />;
  const docs = q.data.documents;
  const open = docs.filter((d) => d.status === "open" || d.status === "partly_paid");
  const paid = docs.filter((d) => d.status === "paid");
  const voided = docs.filter((d) => d.status === "void");
  // Exact decimal strings: sum in cents for the heading only (the rows keep the full values)
  const owed = open.reduce((s, d) => s + Math.round(Number(d.balance) * 100), 0) / 100;
  return (
    <Page eyebrow={bookName} title={words.title} meta={words.meta}>
      {docs.length === 0 ? (
        <Section title={words.title} flush>
          <Empty>{words.none}</Empty>
        </Section>
      ) : (
        <>
          <Section title="Not paid" count={open.length} meta={open.length ? `${money(owed.toFixed(2))} ${words.owed}` : undefined} flush>
            {open.length ? <Table docs={open} kind={kind} /> : <Empty>Everything is paid.</Empty>}
          </Section>
          {paid.length > 0 && (
            <Section title="Paid" count={paid.length} flush collapsible={{ open: open.length === 0 }}>
              <Table docs={paid} kind={kind} />
            </Section>
          )}
          {voided.length > 0 && (
            <Section title="Void" count={voided.length} flush collapsible={{ open: false }}>
              <Table docs={voided} kind={kind} />
            </Section>
          )}
        </>
      )}
    </Page>
  );
}
