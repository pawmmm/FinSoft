// Adding a self-custody wallet by its public address: whose it is (one of the book's owners), its name and the chains
// it is used on. FinSoft creates the wallet's account and syncs its whole history; what it cannot file by a rule
// becomes a question.
import { useState } from "react";
import { chainName } from "../crypto/chains";
import { localWrite } from "../local-write";

export type Owner = { id: string; name: string };
export type Network = { id: string; family: string };
type Added = {
  account_id: string;
  networks: string[];
  not_started: { network: string; error: string }[];
};

const PLACEHOLDER: Record<string, string> = {
  evm: "0x…",
  solana: "Solana address",
  bitcoin: "bc1…, 1… or 3…",
};

export function AddWallet({
  book,
  owners,
  networks,
  onDone,
  onCancel,
}: {
  book: string;
  owners: Owner[];
  networks: Network[];
  onDone: (message: string) => void;
  onCancel: () => void;
}) {
  // one choice per kind of chain: EVM chains share an address, the others are one chain each
  const families = [...new Set(networks.map((n) => n.family))];
  const [owner, setOwner] = useState(owners.length === 1 ? owners[0].id : "");
  const [name, setName] = useState("");
  const [fam, setFam] = useState(families[0] ?? "");
  const evm = networks.filter((n) => n.family === "evm").map((n) => n.id);
  const [chains, setChains] = useState<string[]>(
    evm.includes("ethereum") ? ["ethereum"] : evm.slice(0, 1),
  );
  const [address, setAddress] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const chosen = fam === "evm" ? chains : [fam];
  const familyLabel = (f: string) =>
    f === "evm" ? "Ethereum and EVM chains" : chainName(f);
  const ready =
    !!owner && !!name.trim() && !!address.trim() && chosen.length > 0;
  return (
    <form
      className="exchange-form wallet-add-form"
      aria-label="Add wallet"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!ready) return;
        setBusy(true);
        setError("");
        try {
          const added = await localWrite<Added>("/api/v1/feeds/wallets", {
            book,
            entity_id: owner,
            name: name.trim(),
            address: address.trim(),
            networks: chosen,
          });
          const missed = added.not_started.map(
            (n) => `${chainName(n.network)} (${n.error})`,
          );
          onDone(
            missed.length
              ? `Added ${name.trim()}, but its sync could not start on ${missed.join(", ")}.`
              : `Added ${name.trim()}. Its history is syncing; anything FinSoft cannot file by a rule will appear in Questions.`,
          );
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      {owners.length > 1 && (
        <label>
          Whose wallet
          <select
            value={owner}
            onChange={(e) => setOwner(e.target.value)}
            required
          >
            <option value="">Choose…</option>
            {owners.map((o) => (
              <option key={o.id} value={o.id}>
                {o.name}
              </option>
            ))}
          </select>
        </label>
      )}
      <label>
        Name
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. Hardware wallet"
          maxLength={80}
          required
        />
      </label>
      <label>
        Chain
        <select value={fam} onChange={(e) => setFam(e.target.value)}>
          {families.map((f) => (
            <option key={f} value={f}>
              {familyLabel(f)}
            </option>
          ))}
        </select>
      </label>
      <label className="wallet-add-address">
        Public address
        <input
          value={address}
          onChange={(e) => setAddress(e.target.value)}
          placeholder={PLACEHOLDER[fam] ?? "Public address"}
          autoComplete="off"
          spellCheck={false}
          maxLength={120}
          required
        />
      </label>
      {fam === "evm" && (
        <fieldset className="wallet-add-chains">
          <legend>Synced on</legend>
          {evm.map((n) => (
            <label key={n}>
              <input
                type="checkbox"
                checked={chains.includes(n)}
                onChange={(e) =>
                  setChains((c) =>
                    e.target.checked ? [...c, n] : c.filter((x) => x !== n),
                  )
                }
              />
              {chainName(n)}
            </label>
          ))}
        </fieldset>
      )}
      <span className="wallet-add-actions">
        <button
          type="submit"
          className="primary-button small"
          disabled={busy || !ready}
        >
          {busy ? "Adding…" : "Add wallet"}
        </button>
        <button type="button" className="secondary small" onClick={onCancel}>
          Cancel
        </button>
      </span>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      <p className="form-help">
        Public address only — never a seed phrase or private key. FinSoft reads
        the wallet's whole history; transfers to and from your other wallets are
        filed as transfers, the rest is asked about.
      </p>
    </form>
  );
}
