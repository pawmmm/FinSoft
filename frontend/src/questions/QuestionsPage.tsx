// Questions: synced transactions FinSoft could not classify by a rule. Nothing reaches the ledger until
// it is answered here; "always" turns an answer into a rule for that address.
import { useState } from "react";
import { Link } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { date, decimal, get, money } from "../api";
import { chainName } from "../crypto/chains";
import { localWrite } from "../local-write";
import { bookPath, useBook } from "../books/BookContext";
import { Loading, Page, Problem, Section } from "../ui/Layout";

type Movement = {
  asset: string;
  label: string;
  quantity: string;
  role: string;
  counterparty: string | null;
};
export type Question = {
  id: string;
  kind: string;
  status: string;
  summary: string;
  occurred_at: string | null;
  account: { id: string; name: string; entity_id: string; entity: string; book: string | null };
  network: string;
  tx_hash: string;
  note: string | null;
  failed: boolean;
  movements: Movement[];
  options: string[];
  missing_price: string | null;
  answer: Record<string, unknown> | null;
  entry_id: string | null;
  bank?: {
    institution: string | null;
    account: string | null;
    mask: string | null;
    merchant?: string | null;
    name?: string | null;
    category?: string | null;
    category_detailed?: string | null;
    description?: string | null;
    check_number?: string | null;
    can_always?: boolean;
    payee?: {
      id: string | null;
      name: string | null;
      how: string;
      memo: string | null;
      processor: string | null;
    } | null;
  } | null;
  suggestion?: {
    action?: string;
    category_id?: string;
    account_id?: string;
    splits?: { category_id?: string | null; account_id?: string | null; amount: string | null; memo: string | null }[];
    source?: "lender" | "last_payment" | "ai" | null;
    entry_id?: string;
  } | null;
  ai?: { reason: string | null; confidence: number; applied: string[] } | null;
  document?: { id: string; kind: "invoice" | "bill"; number: string; counterparty: string; issued_on: string; balance: string } | null;
  opening?: { amount: string; day: string; balance: string; synced: string; transactions: number } | null;
  loan?: {
    account: string;
    lender: string | null;
    kind: string;
    source: "lender" | "last_payment" | null;
    principal?: string;
    interest?: string;
    escrow?: string;
    as_of?: string;
    balance?: string | null;
    rate: number | null;
  } | null;
  balance?: { books: string; lender: string; difference: string; day: string; category_id: string | null } | null;
  security?: { ticker: string | null; name: string | null; cusip: string | null; isin: string | null; type: string | null } | null;
  candidates?: { id: string; symbol: string | null; name: string | null; held: string | null }[] | null;
  matches?: { entry_id: string; date: string; payee: string | null; memo: string | null; amount: string }[] | null;
  valuation?: {
    id: string;
    as_of: string;
    value: string;
    low: string | null;
    high: string | null;
    source: string;
    method: string;
    url: string | null;
    change: string;
    previous: { value: string | null; as_of: string | null; source: string };
  } | null;
  purchase?: {
    payment: string;
    merchant: string;
    order_ref: string;
    amount: string;
    kind: "charge" | "refund";
    date: string;
    items: { name: string; amount: string; category: string | null; category_given?: string | null }[];
    current: { account: string; amount: string }[];
    tax?: string;
    shipping?: string;
    fees?: string;
    discount?: string;
    total?: string;
    proposed?: { category: string | null; amount: string }[] | null;
  } | null;
  investment_opening?: {
    day: string;
    cash: string;
    positions: { asset_id: string; security: string | null; quantity: string; cost: string | null; value: string | null }[];
  } | null;
};
type Choices = {
  accounts: { id: string; name: string; entity_id: string; entity: string }[];
  categories: { id: string; name: string; type: string }[];
  entities: { id: string; name: string; kind: string }[];
};

const TITLE: Record<string, string> = {
  unknown_outflow: "Sent to an address FinSoft does not know",
  unknown_inflow: "Received from an address FinSoft does not know",
  complex: "Several assets moved (a swap?)",
  unknown_token: "A token FinSoft has not seen",
  value_needed: "No price for this day",
  bank_outflow: "Paid to a payee FinSoft has not filed before",
  bank_inflow: "Received from a payee FinSoft has not filed before",
  bank_transfer: "A transfer whose other side FinSoft cannot see",
  bank_opening: "Opening balance of a newly connected account",
  bank_balance: "A loan's balance differs from the lender's",
  investment_security: "A security FinSoft cannot identify",
  investment_opening: "Opening positions of a newly connected brokerage account",
  property_value: "A new property value far from the one in force",
  purchase_refile: "An order explains a charge you filed",
};
const OPTION: Record<string, string> = {
  accept: "Use the new value (or the order's split)",
  reject: "Keep what is in force",
  my_account: "My own account",
  payment: "A payment",
  gambling: "A gambling deposit",
  income: "Income",
  trade: "A trade (swap)",
  spam: "Spam — ignore this token",
  keep: "Keep this token",
  value: "Enter its price",
  ignore: "Ignore this transaction",
  refund: "A refund (back to a spending category)",
  opening: "Post this opening balance",
  adjust: "Bring the books to the lender's balance",
  existing: "One of my securities",
  match: "Already in my books",
  new: "A new security",
  document: "Pays an invoice or bill",
};
const isBank = (q: Question) => q.network === "bank";
type SplitRow = { target: string; amount: string; memo: string };
// whole cents from a decimal string, exactly (no binary floats for money)
function cents(value: string): bigint | null {
  const m = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(value.trim());
  if (!m) return null;
  const c = BigInt(m[2]) * 100n + BigInt((m[3] ?? "").padEnd(2, "0") || "0");
  return m[1] ? -c : c;
}
function dollars(c: bigint) {
  const sign = c < 0n ? "-" : "";
  const a = c < 0n ? -c : c;
  return `${sign}${a / 100n}.${(a % 100n).toString().padStart(2, "0")}`;
}
const words = (code: string | null | undefined) =>
  code ? code.charAt(0) + code.slice(1).toLowerCase().replace(/_/g, " ") : "";

/** Open questions of one book (its owners' accounts) */
export function useQuestionCount(book: string) {
  return useQuery({
    queryKey: ["questions", "count", book],
    queryFn: () => get<{ open: number }>(`/questions/count?book=${encodeURIComponent(book)}`),
    refetchInterval: 60_000,
  });
}

function short(text: string | null, n = 10) {
  if (!text) return "";
  return text.length > 2 * n ? `${text.slice(0, n)}…${text.slice(-6)}` : text;
}

function Movements({ q }: { q: Question }) {
  return (
    <ul className="q-moves">
      {q.movements.map((m, i) => (
        <li key={i}>
          <span className={m.quantity.startsWith("-") ? "negative" : "positive"}>
            {m.quantity.startsWith("-") ? "−" : "+"}
            {isBank(q) ? money(m.quantity.replace("-", "")) : decimal(m.quantity.replace("-", ""), 8)}
          </span>{" "}
          {!isBank(q) && <strong>{m.label.length > 18 ? short(m.label, 12) : m.label}</strong>}
          {m.role === "fee" ? (
            <span className="muted"> network fee</span>
          ) : m.counterparty ? (
            <span className={isBank(q) ? "muted" : "muted mono"} title={m.counterparty}>
              {" "}
              {m.quantity.startsWith("-") ? "to" : "from"} {isBank(q) ? m.counterparty : short(m.counterparty)}
            </span>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

function LoanNote({ loan }: { loan: NonNullable<Question["loan"]> }) {
  const who = loan.lender ?? "The lender";
  if (loan.source === "lender")
    return (
      <p className="q-loan" role="note">
        {who} recorded this payment on {date(loan.as_of ?? null)}: principal {money(loan.principal ?? null)}, interest{" "}
        {money(loan.interest ?? null)}, escrow and fees {money(loan.escrow ?? null)}
        {loan.balance ? ` · ${loan.account} balance after it ${money(loan.balance)}` : ""}.
      </p>
    );
  return (
    <p className="q-loan" role="note">
      A payment to {loan.account}. {who} has not reported this payment's figures
      {loan.source === "last_payment"
        ? " — the split repeats how the books split the last payment; check it against the statement."
        : " — enter the principal, interest and escrow from the statement."}
    </p>
  );
}

function AnswerForm({ q, onDone }: { q: Question; onDone: () => void }) {
  const bank = isBank(q);
  const suggested = q.suggestion?.action && q.options.includes(q.suggestion.action) ? q.suggestion.action : q.options[0];
  const [action, setAction] = useState(suggested);
  const [accountId, setAccountId] = useState(q.suggestion?.account_id ?? "");
  const [newAccount, setNewAccount] = useState("");
  const [entityId, setEntityId] = useState(q.account.entity_id);
  const [categoryId, setCategoryId] = useState(q.suggestion?.category_id ?? q.balance?.category_id ?? "");
  const [amount, setAmount] = useState(q.opening?.amount ?? "");
  const [newCategory, setNewCategory] = useState("");
  const [entryId, setEntryId] = useState(q.suggestion?.entry_id ?? q.matches?.[0]?.entry_id ?? "");
  const [assetId, setAssetId] = useState(q.candidates?.length === 1 ? q.candidates[0].id : "");
  // a bank question shows what will be saved: the payee the bank's wording means (or a suggested new one) and what
  // was bought as the memo; the bank's own wording is kept with the entry apart
  const plaidPayee = (q.bank?.merchant ?? q.bank?.name ?? "").slice(0, 120);
  const suggestedPayee = q.bank?.payee;
  // a transfer question offers only a payee already in the books: its wording is usually the owner's own account
  const offered = suggestedPayee ? (suggestedPayee.name ?? "") : plaidPayee;
  const [payee, setPayee] = useState(bank && (suggestedPayee?.id || q.kind !== "bank_transfer") ? offered.slice(0, 120) : "");
  const [always, setAlways] = useState(false);
  const [memo, setMemo] = useState(bank ? (suggestedPayee?.memo ?? "").slice(0, 500) : "");
  const [splits, setSplits] = useState<SplitRow[] | null>(
    q.suggestion?.splits?.length
      ? q.suggestion.splits.map((r) => ({
          target: r.account_id ? `a:${r.account_id}` : r.category_id ? `c:${r.category_id}` : "",
          amount: r.amount ?? "",
          memo: r.memo ?? "",
        }))
      : null,
  );
  const total = cents((q.movements[0]?.quantity ?? "0").replace("-", "")) ?? 0n;
  const splitSum = (splits ?? []).reduce((sum, r) => sum + (cents(r.amount) ?? 0n), 0n);
  const splitting = !!splits && ["payment", "income", "refund"].includes(action); // only these answers carry splits
  const canAlways = !bank || q.bank?.can_always !== false;
  const [symbol, setSymbol] = useState("");
  const [decimals, setDecimals] = useState("");
  const [price, setPrice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const choices = useQuery({
    queryKey: ["questions", "choices", q.account.entity_id, bank],
    queryFn: () =>
      get<Choices>(`/questions/choices?entity_id=${encodeURIComponent(q.account.entity_id)}${bank ? "&kind=bank" : ""}`),
  }).data;
  const outflow = q.kind === "unknown_outflow" || q.movements.some((m) => m.quantity.startsWith("-"));
  const categories = (choices?.categories ?? []).filter((c) => c.type === (action === "income" ? "income" : "expense"));
  const pickCategory = (
    <>
      <label>
        Category
        <select value={categoryId} onChange={(e) => setCategoryId(e.target.value)} required={action !== "income" || bank}>
          <option value="">{action === "income" && !bank ? "Crypto rewards and staking" : "Choose…"}</option>
          <option value="new">New category…</option>
          {categories.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
      </label>
      {categoryId === "new" && (
        <label>
          New category
          <input value={newCategory} onChange={(e) => setNewCategory(e.target.value)} required maxLength={80} />
        </label>
      )}
    </>
  );

  async function submit() {
    const body: Record<string, unknown> = { action };
    if (action === "my_account") {
      if (accountId === "new") Object.assign(body, { new_account: newAccount, entity_id: entityId });
      else body.account_id = accountId;
    }
    if (action === "payment" || action === "income" || action === "refund") {
      if (splits) {
        body.splits = splits.map((r) => ({
          ...(r.target.startsWith("a:") ? { account_id: r.target.slice(2) } : { category_id: r.target.slice(2) }),
          amount: r.amount.trim(),
          ...(r.memo.trim() ? { memo: r.memo.trim() } : {}),
        }));
      } else if (categoryId === "new") body.new_category = newCategory;
      else if (categoryId) body.category_id = categoryId;
      if (payee) body.payee = payee;
    }
    if (action === "existing") body.asset_id = assetId;
    if (action === "match") body.entry_id = entryId;
    if (action === "document" && q.document) body.document_id = q.document.id;
    if (action === "adjust") {
      if (categoryId === "new") body.new_category = newCategory;
      else body.category_id = categoryId;
    }
    if (bank && !["ignore", "opening", "existing", "new", "match"].includes(action)) body.memo = memo.trim(); // empty: no memo
    if (["my_account", "payment", "gambling", "income", "refund"].includes(action) && always && canAlways && !splitting) body.always = true;
    if (action === "opening" && q.opening && amount !== q.opening.amount) body.amount = amount;
    if (action === "keep") Object.assign(body, { symbol, decimals: decimals === "" ? undefined : Number(decimals) });
    if (action === "value" && q.missing_price) body.prices = { [q.missing_price]: price };
    setBusy(true);
    setError("");
    try {
      await localWrite(`/api/v1/questions/${encodeURIComponent(q.id)}/answer`, body);
      onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="q-form"
      aria-label={`Answer: ${q.summary}`}
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <fieldset>
        <legend>What is it?</legend>
        {q.options.map((o) => (
          <label key={o} className="q-option">
            <input type="radio" name={`a-${q.id}`} value={o} checked={action === o} onChange={() => setAction(o)} />
            {o === "my_account"
              ? outflow
                ? "To my own account"
                : "From my own account"
              : o === "document" && q.document
                ? `Pays ${q.document.kind} ${q.document.number} (${q.document.counterparty})`
                : (OPTION[o] ?? o)}
          </label>
        ))}
      </fieldset>
      {action === "my_account" && (
        <div className="q-fields">
          <label>
            Account
            <select value={accountId} onChange={(e) => setAccountId(e.target.value)} required>
              <option value="">Choose…</option>
              {!bank && <option value="new">A new account of mine…</option>}
              {(choices?.accounts ?? [])
                .filter((a) => a.id !== q.account.id)
                .map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name} ({a.entity})
                  </option>
                ))}
            </select>
          </label>
          {accountId === "new" && (
            <>
              <label>
                Name
                <input value={newAccount} onChange={(e) => setNewAccount(e.target.value)} required maxLength={80} />
              </label>
              <label>
                Owner
                <select value={entityId} onChange={(e) => setEntityId(e.target.value)}>
                  {(choices?.entities ?? []).map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.name}
                    </option>
                  ))}
                </select>
              </label>
              <p className="form-help">FinSoft starts syncing this wallet's whole history.</p>
            </>
          )}
        </div>
      )}
      {(action === "payment" || action === "income" || action === "refund") && (
        <div className="q-fields">
          {!splits && pickCategory}
          {bank && splits && (
            <div className="q-splits" role="group" aria-label="Splits">
              {splits.map((r, i) => (
                <div key={i} className="q-split">
                  <select
                    aria-label={`Split ${i + 1} category or account`}
                    value={r.target}
                    required
                    onChange={(e) => setSplits(splits.map((x, j) => (j === i ? { ...x, target: e.target.value } : x)))}
                  >
                    <option value="">Choose…</option>
                    <optgroup label="Spending">
                      {(choices?.categories ?? [])
                        .filter((c) => c.type === "expense")
                        .map((c) => (
                          <option key={c.id} value={`c:${c.id}`}>
                            {c.name}
                          </option>
                        ))}
                    </optgroup>
                    <optgroup label="Income">
                      {(choices?.categories ?? [])
                        .filter((c) => c.type === "income")
                        .map((c) => (
                          <option key={c.id} value={`c:${c.id}`}>
                            {c.name}
                          </option>
                        ))}
                    </optgroup>
                    <optgroup label="Transfer with">
                      {(choices?.accounts ?? [])
                        .filter((a) => a.id !== q.account.id)
                        .map((a) => (
                          <option key={a.id} value={`a:${a.id}`}>
                            {a.name} ({a.entity})
                          </option>
                        ))}
                    </optgroup>
                  </select>
                  <input
                    aria-label={`Split ${i + 1} amount`}
                    value={r.amount}
                    inputMode="decimal"
                    required
                    pattern="-?[0-9]+(\.[0-9]{1,2})?"
                    onChange={(e) => setSplits(splits.map((x, j) => (j === i ? { ...x, amount: e.target.value } : x)))}
                  />
                  <input
                    aria-label={`Split ${i + 1} memo`}
                    placeholder="Memo"
                    value={r.memo}
                    maxLength={200}
                    onChange={(e) => setSplits(splits.map((x, j) => (j === i ? { ...x, memo: e.target.value } : x)))}
                  />
                  {splits.length > 2 && (
                    <button type="button" className="link-button" onClick={() => setSplits(splits.filter((_, j) => j !== i))}>
                      Remove
                    </button>
                  )}
                </div>
              ))}
              <div className="q-split-foot">
                <button
                  type="button"
                  className="link-button"
                  onClick={() => setSplits([...splits, { target: "", amount: dollars(total - splitSum), memo: "" }])}
                >
                  Add a line
                </button>
                <span className={splitSum === total ? "muted" : "negative"}>
                  {splitSum === total ? "Adds up" : `Left to split: ${money(dollars(total - splitSum))}`}
                </span>
                <button type="button" className="link-button" onClick={() => setSplits(null)}>
                  Don't split
                </button>
              </div>
            </div>
          )}
          {bank && !splits && (
            <button
              type="button"
              className="link-button q-split-start"
              onClick={() =>
                setSplits([
                  { target: categoryId && categoryId !== "new" ? `c:${categoryId}` : "", amount: dollars(total), memo: "" },
                  { target: "", amount: "0.00", memo: "" },
                ])
              }
            >
              Split…
            </button>
          )}
          <label>
            {bank ? "Payee" : "Payee (optional)"}
            <input value={payee} onChange={(e) => setPayee(e.target.value)} maxLength={120} />
          </label>
          {bank && suggestedPayee && payee.trim() && (
            <small className="muted">
              {suggestedPayee.id && payee.trim().toLowerCase() === (suggestedPayee.name ?? "").toLowerCase()
                ? "A payee in your books"
                : "A new payee: this bank wording will be remembered for it"}
              {suggestedPayee.processor ? ` · paid through ${suggestedPayee.processor}` : ""}
            </small>
          )}
          {bank && q.ai?.applied?.length ? (
            <small className="muted ai-note">
              Suggested by AI ({Math.round(q.ai.confidence * 100)}% sure){q.ai.reason ? `: ${q.ai.reason}` : ""}
            </small>
          ) : null}
        </div>
      )}
      {action === "keep" && (
        <div className="q-fields">
          <label>
            Symbol
            <input value={symbol} onChange={(e) => setSymbol(e.target.value)} required maxLength={20} />
          </label>
          <label>
            Decimals (if FinSoft asks)
            <input value={decimals} onChange={(e) => setDecimals(e.target.value)} inputMode="numeric" pattern="[0-9]{1,2}" />
          </label>
        </div>
      )}
      {action === "value" && (
        <div className="q-fields">
          <label>
            USD price of one {q.missing_price} on {date(q.occurred_at)}
            <input value={price} onChange={(e) => setPrice(e.target.value)} required inputMode="decimal" pattern="[0-9]+(\.[0-9]+)?" />
          </label>
        </div>
      )}
      {action === "document" && q.document && (
        <div className="q-fields">
          <p className="form-help">
            Records the payment of {q.document.kind} {q.document.number} from {q.document.counterparty} (issued{" "}
            {date(q.document.issued_on)}, {money(q.document.balance)} owed), split by its lines; the {q.document.kind} is
            then paid.
          </p>
        </div>
      )}
      {action === "match" && q.matches && q.matches.length > 0 && (
        <div className="q-fields">
          <label>
            The entry in your books
            <select value={entryId} onChange={(e) => setEntryId(e.target.value)} required>
              {q.matches.map((m) => (
                <option key={m.entry_id} value={m.entry_id}>
                  {date(m.date)} · {m.payee ?? m.memo ?? "Entry"} · {money(m.amount)}
                </option>
              ))}
            </select>
          </label>
          <p className="form-help">The bank's transaction is that entry; nothing new is posted.</p>
        </div>
      )}
      {q.security && (
        <div className="q-fields">
          <p className="form-help">
            Plaid's security: <strong>{q.security.ticker ?? "no ticker"}</strong> {q.security.name ?? ""}
            {q.security.cusip ? ` · CUSIP ${q.security.cusip}` : ""}
            {q.security.type ? ` · ${q.security.type}` : ""}
          </p>
          {action === "existing" && (
            <label>
              Security
              <select value={assetId} onChange={(e) => setAssetId(e.target.value)} required>
                <option value="">Choose…</option>
                {(q.candidates ?? []).map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.symbol ?? "—"} {c.name ?? ""}
                    {c.held ? ` (${decimal(c.held, 8)} held here)` : ""}
                  </option>
                ))}
              </select>
            </label>
          )}
          {action === "new" && <p className="form-help">FinSoft adds it with Plaid's ticker and name.</p>}
        </div>
      )}
      {action === "opening" && q.investment_opening && (
        <div className="q-fields">
          <table className="q-positions">
            <thead>
              <tr>
                <th>Security</th>
                <th className="number">Quantity</th>
                <th className="number">Broker's cost</th>
              </tr>
            </thead>
            <tbody>
              {q.investment_opening.positions.map((p) => (
                <tr key={p.asset_id}>
                  <td>{p.security}</td>
                  <td className="number">{decimal(p.quantity, 8)}</td>
                  <td className="number">{p.cost == null ? "unknown" : money(p.cost)}</td>
                </tr>
              ))}
              <tr>
                <td>Cash</td>
                <td className="number">{money(q.investment_opening.cash)}</td>
                <td />
              </tr>
            </tbody>
          </table>
          <p className="form-help">
            Opening lots on {date(q.investment_opening.day)} at the broker's cost; where the broker reports none, the cost stays unknown.
          </p>
        </div>
      )}
      {action === "adjust" && q.balance && (
        <div className="q-fields">
          <p className="form-help">
            The books say {money(q.balance.books)}, the lender {money(q.balance.lender)} (on {date(q.balance.day)}). FinSoft posts the
            difference, {money(q.balance.difference)}, to the loan against this category — usually interest, when past payments put
            too much or too little on principal.
          </p>
          {pickCategory}
        </div>
      )}
      {action === "opening" && q.opening && (
        <div className="q-fields">
          <label>
            Opening balance on {date(q.opening.day)}
            <input value={amount} onChange={(e) => setAmount(e.target.value)} required inputMode="decimal" pattern="-?[0-9]+(\.[0-9]{1,2})?" />
          </label>
          <p className="form-help">
            The institution's balance {money(q.opening.balance)} less the {q.opening.transactions} transactions synced (
            {money(q.opening.synced)}).
          </p>
        </div>
      )}
      {bank && !["ignore", "opening", "existing", "new", "match"].includes(action) && (
        <div className="q-fields">
          <label>
            Memo
            <input value={memo} onChange={(e) => setMemo(e.target.value)} maxLength={500} />
          </label>
        </div>
      )}
      {["my_account", "payment", "gambling", "income", "refund"].includes(action) && canAlways && !splitting && (
        <label className="q-always">
          <input type="checkbox" checked={always} onChange={(e) => setAlways(e.target.checked)} />
          {bank ? "Always treat this payee this way" : "Always treat this address this way"}
        </label>
      )}
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      <button type="submit" className="primary-button q-submit" disabled={busy || (splitting && splitSum !== total)}>
        {busy ? "Saving…" : "Save answer"}
      </button>
    </form>
  );
}

function PurchaseAnswer({ q, onDone }: { q: Question; onDone: () => void }) {
  const p = q.purchase!;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const answer = async (action: "accept" | "reject") => {
    setBusy(true);
    setError("");
    try {
      await localWrite(`/api/v1/questions/${encodeURIComponent(q.id)}/answer`, { action });
      onDone();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  return (
    <div className="q-valuation">
      <dl>
        <dt>Order</dt>
        <dd>
          {p.merchant} {p.order_ref} · {p.kind === "refund" ? "refund" : "charge"} {money(p.amount)} on {date(p.date)}
        </dd>
        <dt>Its items</dt>
        <dd>
          {p.items.map((i, n) => (
            <div key={n}>
              {i.name} {money(i.amount)}{" "}
              <small>{i.category ?? (i.category_given ? `${i.category_given} (not a category here)` : "no category given")}</small>
            </div>
          ))}
          {[
            ["Tax", p.tax, ""],
            ["Shipping", p.shipping, ""],
            ["Fees", p.fees, ""],
            ["Discount", p.discount, "−"],
          ]
            .filter(([, v]) => v && Number(v) !== 0)
            .map(([label, v, sign]) => (
              <div key={label} className="muted">
                {label} {sign}
                {money(v!)}
              </div>
            ))}
        </dd>
        {p.proposed && (
          <>
            <dt>By its items</dt>
            <dd>
              {p.proposed.map((c, n) => (
                <div key={n}>
                  {c.category ?? "a category to choose"} {money(c.amount)}
                </div>
              ))}
              {(p.items.length > 1 || [p.tax, p.shipping, p.fees, p.discount].some((v) => v && Number(v) !== 0)) && (
                <small className="muted">Tax, shipping, fees and discounts spread over the items by their amounts</small>
              )}
            </dd>
          </>
        )}
        <dt>Filed now as</dt>
        <dd>
          {p.current.map((c, n) => (
            <div key={n}>
              {c.account} {money(c.amount.replace(/^-/, ""))}
            </div>
          ))}
        </dd>
      </dl>
      <div className="app-actions">
        <button className="primary" disabled={busy} onClick={() => void answer("accept")}>
          File it by the order&apos;s items
        </button>
        <button disabled={busy} onClick={() => void answer("reject")}>
          Keep my filing
        </button>
      </div>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

function ValuationAnswer({ q, onDone }: { q: Question; onDone: () => void }) {
  const v = q.valuation!;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const answer = async (action: "accept" | "reject") => {
    setBusy(true);
    setError("");
    try {
      await localWrite(`/api/v1/questions/${encodeURIComponent(q.id)}/answer`, { action });
      onDone();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  return (
    <div className="q-valuation">
      <dl>
        <dt>New value</dt>
        <dd>
          <strong>{money(v.value)}</strong> from{" "}
          {v.url ? (
            <a href={v.url} target="_blank" rel="noreferrer noopener">
              {v.source}
            </a>
          ) : (
            v.source
          )}{" "}
          on {date(v.as_of)}
          {(v.low || v.high) && <small>range {money(v.low)} – {money(v.high)}</small>}
        </dd>
        <dt>In force</dt>
        <dd>
          {money(v.previous.value)} from {v.previous.source}
          {v.previous.as_of ? ` on ${date(v.previous.as_of)}` : ""}
        </dd>
        <dt>Change</dt>
        <dd>{v.change.startsWith("-") ? v.change : `+${v.change}`}%</dd>
      </dl>
      <div className="app-actions">
        <button className="primary" disabled={busy} onClick={() => void answer("accept")}>
          Use the new value
        </button>
        <button disabled={busy} onClick={() => void answer("reject")}>
          Keep the value in force
        </button>
      </div>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export function QuestionsPage() {
  const client = useQueryClient();
  const { id: book, book: bookInfo } = useBook();
  const [status, setStatus] = useState<"open" | "answered">("open");
  const q = useQuery({
    queryKey: ["questions", book, status],
    queryFn: () => get<{ questions: Question[] }>(`/questions?status=${status}&book=${encodeURIComponent(book)}`),
  });
  const done = () => client.invalidateQueries();
  const ai = useQuery({ queryKey: ["ai"], queryFn: () => get<{ paused: { at: string; problem: string } | null }>("/ai") });
  return (
    <Page
      eyebrow={bookInfo?.name ?? book}
      title="Questions"
      aside={
        <div className="segmented" role="tablist" aria-label="Questions">
          {(["open", "answered"] as const).map((st) => (
            <button key={st} role="tab" aria-selected={status === st} aria-pressed={status === st} onClick={() => setStatus(st)}>
              {st === "open" ? "To answer" : "Answered"}
            </button>
          ))}
        </div>
      }
    >
      {ai.data?.paused && status === "open" && (
        <p className="edit-error" role="alert">
          AI suggestions are paused since {date(ai.data.paused.at)}: {ai.data.paused.problem}. New questions get no suggestion until
          it is fixed under <Link to={bookPath(book, "/rules")}>Match rules → AI suggestions</Link>.
        </p>
      )}
      {q.isPending ? (
        <Loading />
      ) : q.isError ? (
        <Problem message={(q.error as Error).message} />
      ) : q.data.questions.length === 0 ? (
        <Section title={status === "open" ? "Nothing to answer" : "No answered questions yet"} meta={status === "open" ? "New transactions are checked after every sync." : undefined} />
      ) : (
        <div className="q-list">
          {q.data.questions.map((x) => (
            <Section
              key={x.id}
              className="q-card"
              label={x.summary}
              title={x.loan ? "A loan payment to split: principal, interest and escrow" : (TITLE[x.kind] ?? x.kind)}
              meta={
                <>
                  {date(x.occurred_at)} · {x.account.name} ({x.account.entity}) ·{" "}
                  {x.valuation || x.purchase ? `Recorded by an agent` : isBank(x) ? (x.bank?.institution ?? "Bank") : chainName(x.network)}
                  {x.failed ? " · failed" : ""}
                </>
              }
              tools={
                !isBank(x) && !x.valuation && !x.purchase && (
                  <span className="mono muted" title={x.tx_hash}>
                    {short(x.tx_hash, 8)}
                  </span>
                )
              }
            >
              {isBank(x) && x.bank && (
                <p className="q-bank">
                  <span className="q-description">{x.bank.description ?? x.bank.name}</span>
                  {x.bank.check_number ? ` · Check ${x.bank.check_number}` : ""}
                  {x.bank.category ? ` · Plaid: ${words(x.bank.category_detailed ?? x.bank.category)}` : ""}
                </p>
              )}
              {!x.valuation && !x.purchase && <Movements q={x} />}
              {x.loan && status === "open" && <LoanNote loan={x.loan} />}
              {x.note && !isBank(x) && <p className="muted">{x.note}</p>}
              {status === "open" ? (
                x.valuation ? (
                  <ValuationAnswer q={x} onDone={done} />
                ) : x.purchase ? (
                  <PurchaseAnswer q={x} onDone={done} />
                ) : (
                  <AnswerForm q={x} onDone={done} />
                )
              ) : (
                <p className="q-answer">
                  Answer: {OPTION[String(x.answer?.action)] ?? String(x.answer?.action ?? "")}
                  {x.status === "dismissed" ? " (ignored)" : ""}
                </p>
              )}
            </Section>
          ))}
        </div>
      )}
    </Page>
  );
}
