// Sidebar account groups for the selected book. Groups start open, sub-groups closed; choices are
// remembered per book. Roll-ups (Crypto Wallets) keep their member wallets hidden until asked.
import { useState } from "react";
import { NavLink } from "react-router";
import { money } from "../api";
import { useAccountTree, type TreeAccount } from "../books/api";
import { bookPath } from "../books/BookContext";

function useOpenState(book: string) {
  const key = `finsoft.tree.${book}`;
  const [open, setOpen] = useState<Record<string, boolean>>(() => {
    try {
      return JSON.parse(localStorage.getItem(key) || "{}");
    } catch {
      return {};
    }
  });
  const toggle = (id: string, fallback: boolean) =>
    setOpen((prev) => {
      const next = { ...prev, [id]: !(prev[id] ?? fallback) };
      try {
        localStorage.setItem(key, JSON.stringify(next));
      } catch {
        /* storage unavailable */
      }
      return next;
    });
  return [open, toggle] as const;
}

const short = (value: string | null) => money(value, 0);

function AccountLink({
  book,
  account,
  child = false,
  balance,
}: {
  book: string;
  account: TreeAccount;
  child?: boolean;
  balance?: string | null;
}) {
  return (
    <NavLink
      to={bookPath(book, `/accounts/${encodeURIComponent(account.id)}`)}
      className={child ? "tree-account tree-child" : "tree-account"}
      title={account.name}
      end
    >
      <span className="tree-name">{account.name}</span>
      <span className="tree-balance">{short(balance === undefined ? account.balance : balance)}</span>
    </NavLink>
  );
}

/** An account with accounts under it (equipment and its accumulated depreciation): one line at the combined
 * balance; opened, the account itself and each one under it. */
function ParentAccount({
  book,
  account,
  open,
  onToggle,
}: {
  book: string;
  account: TreeAccount;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <>
      <button className="tree-account tree-parent" aria-expanded={open} onClick={onToggle} title={account.name}>
        <span className="caret" />
        <span className="tree-name">{account.name}</span>
        <span className="tree-balance">{short(account.balance)}</span>
      </button>
      {open && (
        <>
          <AccountLink book={book} account={account} balance={account.own_balance ?? null} child />
          {account.children!.map((c) => (
            <AccountLink key={c.id} book={book} account={c} child />
          ))}
        </>
      )}
    </>
  );
}

export function AccountTree({ book }: { book: string }) {
  const tree = useAccountTree(book);
  const [open, toggle] = useOpenState(book);
  if (tree.isLoading)
    return <div className="tree-state">Loading accounts…</div>;
  if (tree.error)
    return (
      <div className="tree-state">
        Accounts unavailable: {tree.error.message}
      </div>
    );
  const groups = tree.data!.groups.filter((g) =>
    g.subgroups.some((s) => s.accounts.length),
  );
  return (
    <nav className="account-tree" aria-label="Accounts">
      {groups.map((group) => {
        const groupOpen = open[group.id] ?? true;
        return (
          <section key={group.id}>
            <button
              className="tree-group"
              aria-expanded={groupOpen}
              onClick={() => toggle(group.id, true)}
            >
              <span className="caret" />
              <span className="tree-name">{group.name}</span>
              <span className="tree-balance">{short(group.balance)}</span>
            </button>
            {groupOpen &&
              group.subgroups
                .filter((s) => s.accounts.length)
                .map((sub) => {
                  const id = `${group.id}/${sub.id}`;
                  const subOpen = open[id] ?? false;
                  return (
                    <div key={id} className="tree-subgroup">
                      <button
                        className="tree-sub"
                        aria-expanded={subOpen}
                        onClick={() => toggle(id, false)}
                      >
                        <span className="caret" />
                        <span className="tree-name">{sub.name}</span>
                        <span className="tree-balance">
                          {short(sub.balance)}
                        </span>
                      </button>
                      {subOpen &&
                        sub.accounts.map((account) =>
                          account.kind !== "rollup" && account.children?.length ? (
                            <ParentAccount
                              key={account.id}
                              book={book}
                              account={account}
                              open={open[`acct:${account.id}`] ?? false}
                              onToggle={() => toggle(`acct:${account.id}`, false)}
                            />
                          ) : (
                            <AccountLink
                              key={account.id}
                              book={book}
                              account={account}
                            />
                          ),
                        )}
                    </div>
                  );
                })}
          </section>
        );
      })}
      <div className="tree-total">
        <span>Net worth</span>
        <strong>{short(tree.data!.net_worth)}</strong>
      </div>
    </nav>
  );
}
