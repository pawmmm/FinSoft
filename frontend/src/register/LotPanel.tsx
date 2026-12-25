// The lots a transaction used, behind the register's lot expander; where IRS rules allow, the owner can
// change how lots were identified (the transaction is posted again and the change is logged).
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { date, decimal, get, money } from "../api";
import { localWrite } from "../local-write";

type Relief = {
  id: string;
  lot_id: string | null;
  quantity: string;
  acquired_on: string;
  cost: string | null;
  proceeds: string | null;
  gain: string | null;
  term: string;
  kind: string;
  method: string;
};
type Lots = {
  reliefs: Relief[];
  can_change: boolean;
  why_not: string | null;
  methods: { id: string; label: string }[];
  standing: string | null;
  asset: string | null;
  open_lots: { id: string; acquired_on: string; available: string; cost: string | null }[];
};

/** ``onReplaced``: the transaction is posted again under a new id when its lots change; the register keeps it open. */
export function LotPanel({ entryId, onReplaced }: { entryId: string; onReplaced?: (entryId: string) => void }) {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ["lots", entryId], queryFn: () => get<Lots>(`/ledger/entries/${encodeURIComponent(entryId)}/lots`) });
  const [method, setMethod] = useState("");
  const [picks, setPicks] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  if (q.isPending) return <div className="lot-panel muted">Loading lots…</div>;
  if (q.isError) return <div className="lot-panel" role="alert">{(q.error as Error).message}</div>;
  const d = q.data;
  const disposals = d.reliefs.filter((r) => r.kind !== "transfer");

  async function apply() {
    setBusy(true);
    setError("");
    try {
      const lots = method === "specific" ? Object.entries(picks).filter(([, v]) => v && Number(v) > 0) : undefined;
      const done = await localWrite<{ entry_id?: string }>(`/api/v1/ledger/entries/${encodeURIComponent(entryId)}/lots`, { method, lots }, "PUT");
      if (done?.entry_id && done.entry_id !== entryId) onReplaced?.(done.entry_id);
      await client.invalidateQueries();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="lot-panel" aria-label="Lots used">
      <table>
        <thead>
          <tr>
            <th>Lot acquired</th>
            <th>Use</th>
            <th className="numeric">Quantity</th>
            <th className="numeric">Cost</th>
            <th className="numeric">Proceeds</th>
            <th className="numeric">Gain</th>
            <th>Term</th>
          </tr>
        </thead>
        <tbody>
          {d.reliefs.map((r) => (
            <tr key={r.id}>
              <td>{r.lot_id ? date(r.acquired_on) : "No lot (basis unknown)"}</td>
              <td>{r.kind}</td>
              <td className="numeric">{decimal(r.quantity, 8)}</td>
              <td className="numeric">{r.cost == null ? "Unknown" : money(r.cost)}</td>
              <td className="numeric">{r.proceeds == null ? "" : money(r.proceeds)}</td>
              <td className="numeric">{r.gain == null ? "" : money(r.gain)}</td>
              <td>{r.kind === "transfer" ? "carried" : r.term}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted lot-method">Lots chosen by: {disposals[0]?.method ?? d.reliefs[0]?.method}</p>
      {d.can_change ? (
        <div className="lot-change">
          <label>
            Identify lots by
            <select value={method} onChange={(e) => setMethod(e.target.value)}>
              <option value="">Choose…</option>
              {d.methods.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                  {m.id === d.standing ? " (standing rule)" : ""}
                </option>
              ))}
            </select>
          </label>
          {method === "specific" && (
            <div className="lot-picks">
              {d.open_lots.map((l) => (
                <label key={l.id}>
                  {date(l.acquired_on)} · {decimal(l.available, 8)} available · cost {l.cost == null ? "unknown" : money(l.cost)}
                  <input
                    inputMode="decimal"
                    placeholder="0"
                    value={picks[l.id] ?? ""}
                    onChange={(e) => setPicks({ ...picks, [l.id]: e.target.value })}
                  />
                </label>
              ))}
            </div>
          )}
          <button className="primary-button" disabled={!method || busy} onClick={() => void apply()}>
            {busy ? "Saving…" : "Use these lots"}
          </button>
          {error && (
            <p className="edit-error" role="alert">
              {error}
            </p>
          )}
        </div>
      ) : (
        d.why_not && <p className="muted lot-method">{d.why_not}.</p>
      )}
    </div>
  );
}
