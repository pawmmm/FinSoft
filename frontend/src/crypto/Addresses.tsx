// A wallet's public addresses, in full, each with the chains it is used on.
import { chainName } from "./chains";

export type WalletAddress = { address: string; networks: string[] };

function Address({ a }: { a: WalletAddress }) {
  return (
    <div className="wallet-address">
      <code>{a.address}</code>
      <span className="muted small">
        {a.networks.map(chainName).join(", ")}
      </span>
    </div>
  );
}

export function Addresses({ list }: { list: WalletAddress[] }) {
  if (!list.length) return <span className="muted">—</span>;
  if (list.length === 1) return <Address a={list[0]} />;
  return (
    <details className="wallet-addresses">
      <summary>
        <Address a={list[0]} />
        <span className="muted small">+{list.length - 1} more</span>
      </summary>
      {list.slice(1).map((a) => (
        <Address key={a.address} a={a} />
      ))}
    </details>
  );
}
