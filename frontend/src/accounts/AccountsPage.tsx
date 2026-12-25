// The Accounts page of a book: every account with its kind and balance; rename it, mark it active or inactive
// (inactive: closed, left out of the side menu and home page, its history and balance kept), mark it a retirement
// account (activity inside is not taxed as it happens).
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { get, money } from "../api";
import { localWrite } from "../local-write";
import { bookPath } from "../books/BookContext";
import { EditText } from "../edit/EditText";
import { useBook } from "../books/BookContext";
import { Empty, Loading, Page, Problem, Section } from "../ui/Layout";
import { GroupRow, SubgroupRow } from "../ui/GroupedTable";

type Account = {
  id: string;
  name: string;
  kind: string;
  group: string;
  subgroup: string;
  balance: string;
  unpriced: string[];
  active: boolean;
  retirement: boolean;
};

const KIND: Record<string, string> = {
  company_equity: "Company owned",
  bank: "Bank",
  credit_card: "Credit card",
  cash: "Cash",
  investment: "Investment",
  loan: "Loan",
  property: "Property",
  vehicle: "Vehicle",
  gold: "Gold",
  asset: "Asset",
  crypto_wallet: "Crypto wallet",
  crypto_exchange: "Crypto exchange",
  crypto_service: "Crypto service",
};
const RETIREMENT_KINDS = new Set([
  "investment",
  "crypto_exchange",
  "crypto_wallet",
  "bank",
  "cash",
]);

function Flag({
  account,
  field,
  label,
}: {
  account: Account;
  field: "active" | "retirement";
  label: string;
}) {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <>
      <input
        type="checkbox"
        aria-label={`${label}: ${account.name}`}
        checked={account[field]}
        disabled={busy}
        onChange={async (e) => {
          setBusy(true);
          setError("");
          try {
            await localWrite(
              `/api/v1/ledger/accounts/${encodeURIComponent(account.id)}/${field}`,
              { [field]: e.target.checked },
              "PUT",
            );
            await client.invalidateQueries();
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      />
      {error && (
        <span className="edit-error" role="alert">
          {error}
        </span>
      )}
    </>
  );
}

type Groups = {
  id: string;
  name: string;
  subgroups: { id: string; name: string }[];
}[];

/** The sum of the accounts' balances, as shown on the group and sub-group rows */
const total = (rows: Account[]) => money(rows.reduce((sum, a) => sum + Number(a.balance || 0), 0).toFixed(2));

function Rows({
  book,
  accounts,
  groups,
}: {
  book: string;
  accounts: Account[];
  groups: Groups;
}) {
  if (!accounts.length) return <Empty>No accounts.</Empty>;
  return (
    <table className="accounts-table grouped">
      <thead>
        <tr>
          <th>Account</th>
          <th>Kind</th>
          <th className="numeric">Balance</th>
          <th className="flag">Active</th>
          <th className="flag">Retirement</th>
          <th className="view" aria-label="View" />
        </tr>
      </thead>
      {groups.map((g) => {
        const inGroup = accounts.filter((a) => a.group === g.id);
        if (!inGroup.length) return null;
        return (
          <tbody key={g.id}>
            <GroupRow name={g.name} total={total(inGroup)} span={2} after={3} />
            {g.subgroups.map((sub) => {
              const rows = inGroup.filter((a) => a.subgroup === sub.id);
              if (!rows.length) return null;
              return [
                <SubgroupRow key={`${g.id}/${sub.id}`} name={sub.name} total={total(rows)} span={2} after={3} />,
                ...rows.map((a) => <Row key={a.id} book={book} a={a} />),
              ];
            })}
          </tbody>
        );
      })}
    </table>
  );
}

function Row({ book, a }: { book: string; a: Account }) {
  return (
    <tr className={a.active ? "" : "inactive"}>
      <td>
        {a.kind === "company_equity" ? (
          a.name
        ) : (
        <EditText
          value={a.name}
          label="Account name"
          required
          maxLength={80}
          onSave={(name) =>
            localWrite(`/api/v1/ledger/accounts/${encodeURIComponent(a.id)}/name`, { name })
          }
        />
        )}
      </td>
      <td>{KIND[a.kind] ?? a.kind}</td>
      <td className="numeric">{money(a.balance)}</td>
      <td className="flag">
        {a.kind === "company_equity" ? null : <Flag account={a} field="active" label="Active" />}
      </td>
      <td className="flag">
        {RETIREMENT_KINDS.has(a.kind) ? (
          <Flag account={a} field="retirement" label="Retirement account" />
        ) : null}
      </td>
      <td className="view">
        <Link
          to={bookPath(book, `/accounts/${encodeURIComponent(a.id)}`)}
          aria-label={`View ${a.name}`}
        >
          View
        </Link>
      </td>
    </tr>
  );
}

export function AccountsPage() {
  const { book = "personal" } = useParams();
  const [search, setSearch] = useState("");
  const bookName = useBook().book?.name;
  const q = useQuery({
    queryKey: ["account-list", book],
    queryFn: () =>
      get<{ accounts: Account[]; groups: Groups }>(
        `/books/${encodeURIComponent(book)}/account-list`,
      ),
  });
  useEffect(() => {
    document.title = "Accounts · FinSoft";
  }, []);
  const match = (a: Account) =>
    !search || a.name.toLowerCase().includes(search.toLowerCase());
  const active = (q.data?.accounts ?? []).filter((a) => a.active && match(a));
  const inactive = (q.data?.accounts ?? []).filter(
    (a) => !a.active && match(a),
  );
  return (
    <Page
      eyebrow={bookName}
      title="Accounts"
      className="accounts-page"
      aside={
        <label className="search">
          <input
            aria-label="Search accounts"
            placeholder="Search accounts…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
      }
    >
      {q.isPending ? (
        <Loading />
      ) : q.isError ? (
        <Problem message={(q.error as Error).message} />
      ) : (
        <>
          <Section title="Active" count={active.length} label="Active accounts" flush>
            <Rows book={book} accounts={active} groups={q.data.groups} />
          </Section>
          <Section title="Inactive" count={inactive.length} label="Inactive accounts" flush collapsible={{ open: !!search }}>
            <Rows book={book} accounts={inactive} groups={q.data.groups} />
          </Section>
        </>
      )}
    </Page>
  );
}
