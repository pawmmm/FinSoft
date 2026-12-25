// First-time set-up in two screens. The first asks a name (all that is needed) and a few yes-or-no questions; a yes opens
// its details. It creates the books. The second takes the API keys of what was chosen: they go to the server's secret store,
// and every one can wait, because the same forms are on Sources and Match rules.
import { useEffect, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { get } from "../api";
import { localWrite } from "../local-write";
import { OpenAiKeyForm } from "../rules/AiSuggestions";
import { AddWallet, type Network, type Owner } from "../sources/AddWallet";
import { KeysForm } from "../sources/Banks";
import { Section } from "../ui/Layout";
import { AccountRows, accountAnswers, newRow, type AccountKind, type AccountRow } from "./AccountRows";

export type { AccountKind };
type Company = { key: number; name: string; kind: string; basis: string; fiscal: string; share: string; accounts: AccountRow[] };
type Wants = { accounts: boolean; company: boolean; banks: boolean; crypto: boolean; ai: boolean };

let nextCompany = 0;
const newCompany = (): Company => ({ key: nextCompany++, name: "", kind: "company", basis: "cash", fiscal: "01-01", share: "100", accounts: [] });

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

function Question({
  id,
  title,
  help,
  checked,
  onChange,
  children,
}: {
  id: string;
  title: string;
  help: string;
  checked: boolean;
  onChange: (yes: boolean) => void;
  children?: ReactNode;
}) {
  return (
    <div className={`setup-question ${checked ? "yes" : ""}`}>
      <label>
        <input type="checkbox" checked={checked} aria-describedby={`${id}-help`} onChange={(e) => onChange(e.target.checked)} />
        <span>{title}</span>
      </label>
      <p id={`${id}-help`} className="form-help">
        {help}
      </p>
      {checked && children && <div className="setup-details">{children}</div>}
    </div>
  );
}

function CompanyForm({ c, kinds, onChange, onRemove }: {
  c: Company;
  kinds: AccountKind[];
  onChange: (c: Company) => void;
  onRemove?: () => void;
}) {
  const set = (change: Partial<Company>) => onChange({ ...c, ...change });
  return (
    <fieldset className="setup-company" aria-label={c.name.trim() || "Company"}>
      <div className="setup-fields">
        <label>
          Company name
          <input value={c.name} maxLength={80} required onChange={(e) => set({ name: e.target.value })} />
        </label>
        <label>
          Your share, %
          <input
            value={c.share}
            inputMode="decimal"
            pattern="[0-9]{1,3}(\.[0-9]{1,6})?"
            title="0 to 100"
            required
            onChange={(e) => set({ share: e.target.value })}
          />
        </label>
      </div>
      <details>
        <summary>Tax and accounting details</summary>
        <div className="setup-fields">
          <label>
            Kind
            <select value={c.kind} onChange={(e) => set({ kind: e.target.value })}>
              <option value="company">Company (LLC, corporation, partnership)</option>
              <option value="s_corp">S corporation</option>
            </select>
          </label>
          <label>
            Books kept on
            <select value={c.basis} onChange={(e) => set({ basis: e.target.value })}>
              <option value="cash">Cash basis (most small companies)</option>
              <option value="accrual">Accrual basis</option>
            </select>
          </label>
          <label>
            Fiscal year starts
            <select value={c.fiscal} onChange={(e) => set({ fiscal: e.target.value })}>
              {MONTHS.map((m, i) => (
                <option key={m} value={`${String(i + 1).padStart(2, "0")}-01`}>
                  {m} 1
                </option>
              ))}
            </select>
          </label>
        </div>
      </details>
      <AccountRows label={`Accounts of ${c.name.trim() || "the company"}`} rows={c.accounts} kinds={kinds} onChange={(accounts) => set({ accounts })} />
      {onRemove && (
        <button type="button" className="link-button" onClick={onRemove}>
          Remove this company
        </button>
      )}
    </fieldset>
  );
}

function InfuraKeyForm({ onDone }: { onDone: () => void }) {
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="bank-keys"
      aria-label="Infura key"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          await localWrite("/api/v1/connections/chain:infura/key", { key: key.trim() }, "PUT");
          setKey("");
          onDone();
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <label>
        Infura API key
        <input type="password" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" required maxLength={256} />
      </label>
      <button type="submit" className="primary-button" disabled={busy}>
        {busy ? "Saving…" : "Save key"}
      </button>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      <p className="form-help">
        From developer.metamask.io (Infura). Needed for Ethereum, other EVM chains and Solana; Bitcoin and similar coins need no key. Kept in
        the secret store; never shown again.
      </p>
    </form>
  );
}

function Saved({ children }: { children: ReactNode }) {
  return (
    <p className="setup-saved" role="status">
      {children}
    </p>
  );
}

function Connect({ wants, onFinish }: { wants: Wants; onFinish: (path: string) => void }) {
  const [bank, setBank] = useState(false);
  const [chain, setChain] = useState(false);
  const [ai, setAi] = useState(false);
  const [wallets, setWallets] = useState<string[]>([]);
  const [adding, setAdding] = useState(true);
  const choices = useQuery({
    queryKey: ["setup-wallets"],
    queryFn: () => get<{ owners: Owner[]; networks: Network[] }>("/feeds/wallets?book=personal"),
    enabled: wants.crypto,
  });
  const connecting = wants.banks || wants.crypto;
  return (
    <main className="setup-page">
      <header>
        <span className="signin-name">FinSoft</span>
        <h1>Your books are ready</h1>
        <p>
          {connecting || wants.ai
            ? "Enter the keys you have. Any of them can wait: the same forms are on Sources and Match rules."
            : "Add accounts, wallets and bank connections any time on Sources."}
        </p>
      </header>
      {wants.banks && (
        <Section title="Banks and cards" meta="Plaid reads your accounts; you sign in to each bank in Plaid's own window.">
          {bank ? <Saved>Plaid keys saved. Connect each bank on Sources.</Saved> : <KeysForm environment={null} onDone={() => setBank(true)} />}
        </Section>
      )}
      {wants.crypto && (
        <Section title="Self-custody crypto" meta="FinSoft reads public addresses. It never asks for a seed phrase or a private key.">
          {chain ? <Saved>Infura key saved.</Saved> : <InfuraKeyForm onDone={() => setChain(true)} />}
          {wallets.map((w, i) => (
            <Saved key={i}>{w}</Saved>
          ))}
          {choices.data && adding && (
            <AddWallet
              key={wallets.length}
              book="personal"
              owners={choices.data.owners}
              networks={choices.data.networks}
              onDone={(message) => {
                setWallets((w) => [...w, message]);
                setAdding(false);
              }}
              onCancel={() => setAdding(false)}
            />
          )}
          {!adding && (
            <button type="button" className="link-button" onClick={() => setAdding(true)}>
              Add {wallets.length ? "another" : "a"} wallet
            </button>
          )}
        </Section>
      )}
      {wants.ai && (
        <Section title="Suggested categories" meta="OpenAI charges for this. Match rules lists what is sent and limits the monthly spend.">
          {ai ? <Saved>OpenAI key saved. The model and a monthly limit are on Match rules.</Saved> : <OpenAiKeyForm onDone={() => setAi(true)} />}
        </Section>
      )}
      <div className="setup-actions">
        <button type="button" className="primary-button" onClick={() => onFinish(connecting ? "/b/personal/sources" : "/b/personal")}>
          {connecting ? "Continue to Sources" : "Open my books"}
        </button>
      </div>
    </main>
  );
}

export function SetupPage({ kinds, onFinish }: { kinds: AccountKind[]; onFinish: (path: string) => void }) {
  const [created, setCreated] = useState(false);
  const [name, setName] = useState("");
  const [wants, setWants] = useState<Wants>({ accounts: false, company: false, banks: false, crypto: false, ai: false });
  const [accounts, setAccounts] = useState<AccountRow[]>(() => [newRow()]);
  const [companies, setCompanies] = useState<Company[]>(() => [newCompany()]);
  const [categories, setCategories] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const want = (key: keyof Wants) => (yes: boolean) => setWants((w) => ({ ...w, [key]: yes }));
  useEffect(() => {
    document.title = "Set up · FinSoft";
  }, []);
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [created]);
  if (created) return <Connect wants={wants} onFinish={onFinish} />;
  return (
    <main className="setup-page">
      <header>
        <span className="signin-name">FinSoft</span>
        <h1>Set up your books</h1>
        <p>Only your name is needed. Your books are kept on this installation; skip anything you are not sure about.</p>
      </header>
      <form
        className="setup-form"
        aria-label="Set up"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            await localWrite("/api/v1/setup", {
              name: name.trim(),
              starter_categories: categories,
              accounts: wants.accounts ? accountAnswers(accounts) : [],
              companies: wants.company
                ? companies.map((c) => ({
                    name: c.name.trim(),
                    kind: c.kind,
                    basis: c.basis,
                    fiscal_year_start: c.fiscal,
                    ownership_percent: c.share.trim(),
                    starter_categories: categories,
                    accounts: accountAnswers(c.accounts),
                  }))
                : [],
            });
            setCreated(true);
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <label className="setup-name">
          Your name, or your household's
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoComplete="name" required autoFocus />
        </label>
        <Question
          id="accounts"
          title="Do you want to enter accounts by hand?"
          help="Cash, or accounts you will not connect. Connected accounts are added from your bank with their balances, so leave those out."
          checked={wants.accounts}
          onChange={want("accounts")}
        >
          <AccountRows label="Your accounts" rows={accounts} kinds={kinds} onChange={setAccounts} />
        </Question>
        <Question
          id="company"
          title="Do you have a company you control?"
          help="It gets its own books, with a balance sheet and a profit and loss statement. Your share of it shows in your net worth."
          checked={wants.company}
          onChange={want("company")}
        >
          {companies.map((c) => (
            <CompanyForm
              key={c.key}
              c={c}
              kinds={kinds}
              onChange={(next) => setCompanies((all) => all.map((x) => (x.key === c.key ? next : x)))}
              onRemove={companies.length > 1 ? () => setCompanies((all) => all.filter((x) => x.key !== c.key)) : undefined}
            />
          ))}
          <button type="button" className="link-button" onClick={() => setCompanies((all) => [...all, newCompany()])}>
            Add another company
          </button>
        </Question>
        <Question
          id="banks"
          title="Do you want banks and cards to sync automatically?"
          help="You will need your own Plaid API keys (dashboard.plaid.com)."
          checked={wants.banks}
          onChange={want("banks")}
        />
        <Question
          id="crypto"
          title="Do you hold crypto in a wallet you control?"
          help="You will need its public address and, for Ethereum, other EVM chains and Solana, an Infura API key (developer.metamask.io)."
          checked={wants.crypto}
          onChange={want("crypto")}
        />
        <Question
          id="ai"
          title="Do you want suggested payees and categories?"
          help="You will need an OpenAI API key, which costs money to use. The bank's wording, amount and date of new transactions and your category names are sent to OpenAI. You decide on every suggestion."
          checked={wants.ai}
          onChange={want("ai")}
        />
        <details className="setup-more">
          <summary>More options</summary>
          <label>
            <input type="checkbox" checked={categories} onChange={(e) => setCategories(e.target.checked)} />
            <span>Start with common income and expense categories</span>
          </label>
        </details>
        {error && (
          <p className="edit-error" role="alert">
            {error}
          </p>
        )}
        <div className="setup-actions">
          <button type="submit" className="primary-button" disabled={busy || !name.trim()}>
            {busy ? "Creating…" : "Create my books"}
          </button>
        </div>
      </form>
    </main>
  );
}
