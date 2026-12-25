// Wallet syncing of one book's wallets: how often each is checked for new activity. Automatic checks every day
// (at 5 AM) when the account moved in the last year, else weekly; "Off" stops syncing a wallet you no longer use.
// "Add wallet" adds a self-custody wallet by its public address.
import { useState } from "react";
import { AddWallet, type Network, type Owner } from "./AddWallet";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { date, get } from "../api";
import { chainName } from "../crypto/chains";
import { localWrite } from "../local-write";
import { Empty, Section } from "../ui/Layout";

type Wallet = {
  account_id: string;
  name: string;
  entity: string;
  last_activity: string | null;
  mode: "auto" | "daily" | "weekly" | "off";
  checked: "daily" | "weekly" | "off";
  networks: string[];
  last_checked: string | null;
};

const CHECKED: Record<string, string> = {
  daily: "Daily",
  weekly: "Weekly",
  off: "Not synced",
};

export function WalletSync({ book }: { book: string }) {
  const client = useQueryClient();
  const q = useQuery({
    queryKey: ["feeds", "wallets", book],
    queryFn: () =>
      get<{
        wallets: Wallet[];
        unread: Record<string, number>;
        owners: Owner[];
        networks: Network[];
      }>(`/feeds/wallets?book=${encodeURIComponent(book)}`),
  });
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState("");
  if (q.isPending || q.isError) return null;
  const canAdd = q.data.owners.length > 0 && q.data.networks.length > 0;
  async function change(w: Wallet, mode: string) {
    setError("");
    try {
      await localWrite(
        `/api/v1/feeds/wallets/${encodeURIComponent(w.account_id)}`,
        { mode },
        "PUT",
      );
      await client.invalidateQueries({ queryKey: ["feeds", "wallets"] });
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <Section
      title="Wallet syncing"
      count={q.data.wallets.length}
      meta="Checked daily at 5 AM, quiet wallets weekly. Turn off wallets you no longer use."
      flush
      className="wallet-sync"
      tools={
        canAdd && !adding ? (
          <button
            type="button"
            className="secondary small"
            onClick={() => {
              setAdding(true);
              setNotice("");
            }}
          >
            Add wallet
          </button>
        ) : undefined
      }
    >
      {adding && (
        <div className="wallet-add">
          <AddWallet
            book={book}
            owners={q.data.owners}
            networks={q.data.networks}
            onCancel={() => setAdding(false)}
            onDone={(message) => {
              setAdding(false);
              setNotice(message);
              void client.invalidateQueries();
            }}
          />
        </div>
      )}
      {notice && (
        <p className="wallet-notice" role="status">
          {notice}
        </p>
      )}
      {Object.keys(q.data.unread ?? {}).length > 0 && (
        <p className="muted wallet-unread">
          Transactions FinSoft cannot read yet (kept, not asked about):{" "}
          {Object.entries(q.data.unread)
            .map(([n, c]) => `${chainName(n)} ${c}`)
            .join(", ")}
          .
        </p>
      )}
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      {q.data.wallets.length === 0 ? (
        <Empty>No wallets yet.</Empty>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Wallet</th>
                <th>Chains</th>
                <th>Last activity</th>
                <th>Checked</th>
                <th>Setting</th>
              </tr>
            </thead>
            <tbody>
              {q.data.wallets.map((w) => (
                <tr key={w.account_id}>
                  <td>{w.name}</td>
                  <td>{w.networks.map(chainName).join(", ")}</td>
                  <td>{w.last_activity ? date(w.last_activity) : "None"}</td>
                  <td>{CHECKED[w.checked]}</td>
                  <td>
                    <select
                      aria-label={`Syncing for ${w.name}`}
                      value={w.mode}
                      onChange={(e) => void change(w, e.target.value)}
                    >
                      <option value="auto">Automatic</option>
                      <option value="daily">Daily</option>
                      <option value="weekly">Weekly (low activity)</option>
                      <option value="off">Off (no longer used)</option>
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}
