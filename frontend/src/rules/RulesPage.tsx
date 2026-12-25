// Match rules: how FinSoft files new transactions without asking — rules you made by answering "Always",
// the built-in rules, and what it learned from how your books filed each payee.
import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router";
import { useBook } from "../books/BookContext";
import { date, get, money } from "../api";
import { localWrite } from "../local-write";
import { EditChoice } from "../edit/EditChoice";
import { EditText } from "../edit/EditText";
import { useCounterOptions } from "../register/ChangeCounter";
import { Empty, Loading, Page, Problem, Section } from "../ui/Layout";
import { AiSuggestions } from "./AiSuggestions";

type Rule = {
  id: string;
  kind: string;
  feed: "bank" | "crypto" | "books";
  match: string | null;
  action: string;
  target: string | null;
  payee: string | null;
  description: string | null;
  since: string;
  removable: boolean;
  active: boolean;
  why_inactive?: string;
  all_books?: boolean;
};
type Learned = {
  payee: string;
  times: number;
  of: number;
  kind: "category" | "account";
  target: string | null;
  target_id: string | null;
  entity_id: string | null;
  seen_on: string | null;
  mode: "auto" | "suggest" | "off";
  automatic: boolean;
  removed: boolean;
  edited: boolean;
};

const editLearned = (body: { payee: string; entity_id: string | null; mode?: string; target_id?: string; reset?: boolean }) =>
  localWrite("/api/v1/rules/learned", body, "PUT");

/** One payee learned from the books: what it is filed to (click to change), automatic or a suggestion, remove or
 * restore. Edits are the owner's and win over the history; Reset goes back to it. */
function LearnedRow({ l, busy, act }: { l: Learned; busy: string; act: Act }) {
  const [open, setOpen] = useState(false);
  const options = useCounterOptions(l.entity_id ?? "", open);
  const text = l.target ? (l.kind === "account" ? `Transfer: ${l.target}` : l.target) : "Not set";
  return (
    <tr className={l.removed ? "rule-inactive" : ""}>
      <td>
        {l.payee}
        {l.edited && <small>changed by you</small>}
      </td>
      <td>
        {l.removed ? (
          text
        ) : (
          <EditChoice
            text={text}
            label="Filed to"
            options={options}
            onOpen={() => setOpen(true)}
            onSave={(target_id) => editLearned({ payee: l.payee, entity_id: l.entity_id, target_id })}
          />
        )}
        {l.seen_on && <small>from {l.seen_on}</small>}
      </td>
      <td className="numeric">{l.times ? `${l.times} of ${l.of}` : "—"}</td>
      <td>
        {l.removed ? (
          <span className="muted">Removed</span>
        ) : (
          <select
            aria-label={`Filing for ${l.payee}`}
            value={l.mode}
            disabled={!!busy}
            onChange={(e) => void act(`mode:${l.payee}`, () => editLearned({ payee: l.payee, entity_id: l.entity_id, mode: e.target.value }))}
          >
            <option value="auto">Automatic</option>
            <option value="suggest">Suggestion</option>
          </select>
        )}
      </td>
      <td className="row-actions">
        {l.edited && !l.removed && (
          <button type="button" className="link-button" disabled={!!busy} onClick={() => void act(`reset:${l.payee}`, () => editLearned({ payee: l.payee, entity_id: l.entity_id, reset: true }))}>
            Reset
          </button>
        )}
        {l.removed ? (
          <button type="button" className="link-button" disabled={!!busy} onClick={() => void act(`reset:${l.payee}`, () => editLearned({ payee: l.payee, entity_id: l.entity_id, reset: true }))}>
            Restore
          </button>
        ) : (
          <button
            type="button"
            className="link-button"
            aria-label={`Remove ${l.payee}`}
            disabled={!!busy}
            onClick={() => void act(`off:${l.payee}`, () => editLearned({ payee: l.payee, entity_id: l.entity_id, mode: "off" }))}
          >
            Remove
          </button>
        )}
      </td>
    </tr>
  );
}
type AccountRule = {
  id: string;
  account_id: string;
  account: string | null;
  entity_id: string | null;
  category_id: string;
  category: string | null;
  mode: "auto" | "suggest";
  since: string;
};
type OwnerAccount = { chosen: string | null; account_id: string | null; account: string | null; choices: { id: string; name: string }[] };
type OwnerEquity = { entity_id: string; entity: string; contributions: OwnerAccount; distributions: OwnerAccount };
type Rules = {
  rules: Rule[];
  account_rules: AccountRule[];
  learned: Learned[];
  learn_from_history: boolean;
  review_above: string | null;
  owner_equity: OwnerEquity[];
};
type Act = (label: string, run: () => Promise<unknown>) => Promise<void>;
type BankChoices = { accounts: { id: string; name: string; entity_id: string; entity: string }[] };

const setAccountRule = (account_id: string, category_id: string, mode: string) =>
  localWrite("/api/v1/rules/accounts", { account_id, category_id, mode }, "PUT");

const DECIDES = "finsoft";

/** Which equity account a company files its owners' money in (contributions) or out (distributions) on */
function OwnerEquityLine({ company, kind }: { company: OwnerEquity; kind: "contributions" | "distributions" }) {
  const a = company[kind];
  const own = kind === "contributions" ? "Owner contributions" : "Owner distributions";
  const options = [
    { id: DECIDES, label: "Let FinSoft decide", full: "Let FinSoft decide", group: "" },
    ...a.choices.map((c) => ({ id: c.id, label: c.name, full: c.name, group: "Equity accounts" })),
  ];
  const text = a.account ?? `its own “${own} — owner”`;
  return (
    <p className="rule-line">
      {kind === "contributions" ? "Money in from an owner" : "Money out to an owner"} is filed on{" "}
      <EditChoice
        text={a.chosen ? text : `${text} (FinSoft decides)`}
        label={kind === "contributions" ? "Owner contributions account" : "Owner distributions account"}
        options={options}
        onSave={(id) =>
          localWrite("/api/v1/rules/owner-equity", { entity_id: company.entity_id, kind, account_id: id === DECIDES ? null : id }, "PUT")
        }
      />
      .
    </p>
  );
}

/** A category of one owner, chosen with the type-ahead (used where a choice is kept until another button saves it) */
function CategoryPicker({ ownerId, value, onPick }: { ownerId: string; value: { id: string; name: string } | null; onPick: (c: { id: string; name: string }) => void }) {
  const [open, setOpen] = useState(false);
  const options = useCounterOptions(ownerId, open)?.filter((o) => o.group !== "Transfer with");
  return (
    <EditChoice
      text={value?.name ?? "Choose a category"}
      label="Category"
      options={options}
      onOpen={() => setOpen(true)}
      onSave={async (id) => onPick({ id, name: options?.find((o) => o.id === id)?.full ?? id })}
    />
  );
}

function AccountRuleRow({ r, busy, act }: { r: AccountRule; busy: string; act: Act }) {
  const [open, setOpen] = useState(false);
  const options = useCounterOptions(r.entity_id ?? "", open)?.filter((o) => o.group !== "Transfer with");
  return (
    <tr>
      <td>{r.account}</td>
      <td>
        <EditChoice
          text={r.category ?? "—"}
          label="Filed to"
          options={options}
          onOpen={() => setOpen(true)}
          onSave={(category) => setAccountRule(r.account_id, category, r.mode)}
        />
      </td>
      <td>
        <select
          aria-label={`Filing for ${r.account}`}
          value={r.mode}
          disabled={!!busy}
          onChange={(e) => void act(`account:${r.id}`, () => setAccountRule(r.account_id, r.category_id, e.target.value))}
        >
          <option value="auto">Automatic</option>
          <option value="suggest">Suggestion</option>
        </select>
      </td>
      <td>{date(r.since)}</td>
      <td className="row-actions">
        <button
          type="button"
          className="link-button"
          aria-label={`Remove the rule for ${r.account}`}
          disabled={!!busy}
          onClick={() => void act(r.id, () => localWrite(`/api/v1/rules/${encodeURIComponent(r.id)}/remove`, {}))}
        >
          Remove
        </button>
      </td>
    </tr>
  );
}

/** A new account rule: the account, the category (of the account's owner), automatic or suggestion */
function AddAccountRule({ taken, owners, busy, act }: { taken: Set<string>; owners: string[]; busy: string; act: Act }) {
  const accounts = useQuery({
    queryKey: ["questions", "choices", "bank"],
    queryFn: () => get<BankChoices>("/questions/choices?entity_id=any&kind=bank"),
  }).data?.accounts.filter((a) => !taken.has(a.id) && owners.includes(a.entity_id));
  const [account, setAccount] = useState("");
  const [category, setCategory] = useState<{ id: string; name: string } | null>(null);
  const [mode, setMode] = useState("auto");
  const owner = accounts?.find((a) => a.id === account)?.entity_id ?? "";
  const entities = [...new Set((accounts ?? []).map((a) => a.entity))];
  return (
    <tr className="add-row">
      <td>
        <select
          aria-label="Account for a new rule"
          value={account}
          onChange={(e) => {
            setAccount(e.target.value);
            setCategory(null);
          }}
        >
          <option value="">Add a rule for an account…</option>
          {entities.map((name) => (
            <optgroup key={name} label={name}>
              {(accounts ?? [])
                .filter((a) => a.entity === name)
                .map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
            </optgroup>
          ))}
        </select>
      </td>
      <td>{account ? <CategoryPicker key={account} ownerId={owner} value={category} onPick={setCategory} /> : <span className="muted">—</span>}</td>
      <td>
        <select aria-label="Filing for the new rule" value={mode} onChange={(e) => setMode(e.target.value)} disabled={!account}>
          <option value="auto">Automatic</option>
          <option value="suggest">Suggestion</option>
        </select>
      </td>
      <td />
      <td className="row-actions">
        <button
          type="button"
          className="primary-button small"
          disabled={!!busy || !account || !category}
          onClick={() =>
            void act("add-account-rule", async () => {
              await setAccountRule(account, category!.id, mode);
              setAccount("");
              setCategory(null);
              setMode("auto");
            })
          }
        >
          Add rule
        </button>
      </td>
    </tr>
  );
}

/** Rows that render a page at a time, the next page as the list scrolls into view */
function useLazyCount(total: number, reset: unknown, step = 100) {
  const [shown, setShown] = useState(step);
  const more = useRef<HTMLTableRowElement>(null);
  useEffect(() => setShown(step), [reset, step]);
  useEffect(() => {
    const el = more.current;
    if (!el || shown >= total) return;
    const watch = new IntersectionObserver((seen) => seen[0].isIntersecting && setShown((n) => n + step), { rootMargin: "600px" });
    watch.observe(el);
    return () => watch.disconnect();
  }, [shown, total, step]);
  return { shown, more };
}

const ACTION: Record<string, string> = {
  payment: "Payment to",
  income: "Income to",
  refund: "Refund to",
  my_account: "Transfer with",
  split: "Split:",
  gambling: "Gambling deposit",
  spam: "Spam — ignore",
  keep: "Keep as",
};

const BUILT_IN = [
  ["Already in the books", "A bank or card transaction with the same amount within 4 days of an entry on that account is not posted again."],
  ["Transfers between connected accounts", "A transfer, card payment or savings move pairs with the opposite amount on another connected account (any bank) within 5 days; both sides post through Transfers in transit. Until the other side arrives it waits up to 5 days, then asks."],
  ["Pending transactions", "Wait until the bank posts them."],
  ["Wallets", "Crypto moving between your own wallets is a transfer; across owners it is a contribution, distribution or intercompany balance."],
  ["Network fees", "The coin spent is disposed of at market value against Network and exchange fees."],
  ["Dust", "A receipt of a known token worth less than $1 from an unknown sender is income (Dust received)."],
  ["Everything else", "A question. Nothing enters the books until it is answered."],
];

export function RulesPage() {
  const client = useQueryClient();
  const { book = "personal" } = useParams();
  const bookInfo = useBook().book;
  const owners = bookInfo?.owners ?? [book];
  const q = useQuery({ queryKey: ["rules", book], queryFn: () => get<Rules>(`/rules?book=${encodeURIComponent(book)}`) });
  const [filter, setFilter] = useState("");
  const [showRemoved, setShowRemoved] = useState(false);
  const lazyKey = `${filter}|${showRemoved}`;
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  useEffect(() => {
    document.title = "Match rules · FinSoft";
  }, []);
  const removed = (q.data?.learned ?? []).filter((l) => l.removed).length;
  const learned = useMemo(
    () =>
      (q.data?.learned ?? []).filter(
        (l) => (showRemoved || !l.removed) && (!filter || `${l.payee} ${l.target}`.toLowerCase().includes(filter.toLowerCase())),
      ),
    [q.data, filter, showRemoved],
  );
  const { shown, more } = useLazyCount(learned.length, lazyKey);
  async function act(label: string, run: () => Promise<unknown>) {
    setBusy(label);
    setError("");
    try {
      await run();
      await client.invalidateQueries();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }
  if (q.isPending) return <Loading />;
  if (q.isError) return <Problem message={q.error.message} />;
  const mine = q.data.rules.filter((r) => r.removable);
  const setup = q.data.rules.filter((r) => !r.removable);
  return (
    <Page eyebrow={bookInfo?.name ?? book} title="Match rules" className="rules-page">
      {error && (
        <p className="edit-error page-error" role="alert">
          {error}
        </p>
      )}
      <Section
        title="Account rules"
        count={q.data.account_rules.length}
        meta="Everything spent from the account — a card, bank account or wallet — goes to one category, ahead of every other rule. Payments and transfers between your own accounts still pair."
        flush
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Account</th>
                <th>Filed to</th>
                <th>Filing</th>
                <th>Since</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {q.data.account_rules.map((r) => (
                <AccountRuleRow key={r.id} r={r} busy={busy} act={act} />
              ))}
              <AddAccountRule taken={new Set(q.data.account_rules.map((r) => r.account_id))} owners={owners} busy={busy} act={act} />
            </tbody>
          </table>
        </div>
      </Section>

      <Section title="Exception">
        <p className="rule-line">
          Charges above{" "}
          <EditText
            value={q.data.review_above ? money(q.data.review_above) : ""}
            label="Always ask above"
            placeholder="no limit — set an amount"
            maxLength={20}
            onSave={(above) => localWrite("/api/v1/rules/review", { above: above || null, book }, "PUT")}
          />{" "}
          are always asked, even when a rule would file them; the rule's category is the suggestion.
        </p>
      </Section>

      {q.data.owner_equity.length > 0 && (
        <Section
          title="Money from and to the owners"
          meta="An owner's money paid into the company, or taken out, is filed on these equity accounts — by the bank and crypto feeds and by your answers. What is already in the books stays."
        >
          {q.data.owner_equity.map((o) => (
            <div key={o.entity_id}>
              {q.data.owner_equity.length > 1 && <h3 className="rule-owner">{o.entity}</h3>}
              <OwnerEquityLine company={o} kind="contributions" />
              <OwnerEquityLine company={o} kind="distributions" />
            </div>
          ))}
        </Section>
      )}

      <AiSuggestions />

      <Section title="Your rules" count={mine.length} meta={'Made when you answer a question with "Always". Remove one to be asked again.'} flush>
        {mine.length === 0 ? (
          <Empty>No rules yet.</Empty>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>When</th>
                  <th>Then</th>
                  <th>Since</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {mine.map((r) => (
                  <tr key={r.id} className={r.active ? "" : "rule-inactive"}>
                    <td className="rule-cell" title={[r.match, r.active ? "" : `Not applied: ${r.why_inactive}`].filter(Boolean).join(" · ")}>
                      {r.match}
                      <small>
                        {r.feed === "bank" ? "Banks and cards" : "Crypto"}
                        {r.all_books ? " · all books" : ""}
                      </small>
                      {!r.active && <small className="negative">Not applied: {r.why_inactive}</small>}
                    </td>
                    <td className="rule-cell" title={`${ACTION[r.action] ?? r.action} ${r.target ?? ""}${r.payee ? ` · Payee: ${r.payee}` : ""}`}>
                      {ACTION[r.action] ?? r.action} {r.target ?? ""}
                      {r.payee && <small>Payee: {r.payee}</small>}
                    </td>
                    <td className="nowrap">{date(r.since)}</td>
                    <td>
                      <button
                        type="button"
                        className="link-button"
                        aria-label={`Remove rule ${r.match}`}
                        disabled={!!busy}
                        onClick={() => void act(r.id, () => localWrite(`/api/v1/rules/${encodeURIComponent(r.id)}/remove`, {}))}
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section title="Built-in rules">
        <dl className="rules-builtin">
          {BUILT_IN.map(([name, text]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{text}</dd>
            </div>
          ))}
          {setup.map((r) => (
            <div key={r.id}>
              <dt>{r.kind.replace(/_/g, " ")}</dt>
              <dd>{r.description}</dd>
            </div>
          ))}
        </dl>
      </Section>

      <Section
        title="Learned from your books"
        count={learned.length}
        meta="Payees filed the same way at least twice and 80% of the time (last three years) are filed automatically; the rest are suggestions. Click where one is filed to change it."
        flush
        tools={
          <>
            <label className="search">
              <input
                type="search"
                placeholder="Find a payee or category"
                aria-label="Find a payee or category"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            </label>
            <label className="field-inline">
            <input
              type="checkbox"
              checked={q.data.learn_from_history}
              disabled={!!busy}
              onChange={(e) =>
                void act("learn", () => localWrite("/api/v1/rules/settings", { learn_from_history: e.target.checked, book }, "PUT"))
              }
            />
              File these automatically
            </label>
            {removed > 0 && (
              <label className="field-inline">
                <input type="checkbox" checked={showRemoved} onChange={(e) => setShowRemoved(e.target.checked)} />
                Show removed ({removed})
              </label>
            )}
          </>
        }
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Payee words</th>
                <th>Filed to</th>
                <th className="numeric">Times</th>
                <th>Filing</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {learned.slice(0, shown).map((l) => (
                <LearnedRow key={`${l.payee}-${l.seen_on}`} l={l} busy={busy} act={act} />
              ))}
              {shown < learned.length && (
                <tr ref={more} className="lazy-row">
                  <td colSpan={5}>
                    <span className="spinner" /> Loading more…
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Section>
    </Page>
  );
}
