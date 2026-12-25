// A property account's value figure: click it to record a value by hand. The value is posted to the ledger as a
// revaluation entry on its day (the register shows it); see property/service.py.
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { money } from "../api";
import { localWrite } from "../local-write";

const METHOD: Record<string, string> = {
  judgement: "My judgement",
  estimate: "An estimate",
  appraisal: "An appraisal",
  sale: "A sale price",
};

/** The page's value figure for a property account: click it to record a value by hand (in force from its day; the
 * owner's own value is not held for review). */
export function EditableValue({ book, accountId, value, asOf }: { book: string; accountId: string; value: string; asOf: string }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [amount, setAmount] = useState("");
  const [day, setDay] = useState(asOf);
  const [source, setSource] = useState("Owner");
  const [method, setMethod] = useState("judgement");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async () => {
    setBusy(true);
    setError("");
    try {
      await localWrite(`/api/v1/books/${encodeURIComponent(book)}/accounts/${encodeURIComponent(accountId)}/value`, {
        value: amount.replace(/[$,\s]/g, ""),
        as_of: day,
        source: source.trim(),
        method,
        url: url.trim() || null,
      });
      await client.invalidateQueries();
      setOpen(false);
      setAmount("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="figure value-edit">
      <span>Value</span>
      <button className="value-button" title="Record a new value" aria-expanded={open} onClick={() => setOpen(!open)}>
        <strong>{money(value)}</strong>
      </button>
      {open && (
        <form
          className="value-form"
          aria-label="Record a value"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <label>
            New value
            <input value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" placeholder={value} autoFocus required />
          </label>
          <label>
            From
            <input type="date" value={day} max={asOf} onChange={(e) => setDay(e.target.value)} required />
          </label>
          <label>
            Source
            <input value={source} onChange={(e) => setSource(e.target.value)} maxLength={60} required />
          </label>
          <label>
            How
            <select value={method} onChange={(e) => setMethod(e.target.value)}>
              {Object.entries(METHOD).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <label>
            Link (optional)
            <input value={url} onChange={(e) => setUrl(e.target.value)} maxLength={500} placeholder="https://…" />
          </label>
          <div className="app-actions">
            <button className="primary" type="submit" disabled={busy || !amount.trim()}>
              {busy ? "Saving…" : "Save"}
            </button>
            <button type="button" disabled={busy} onClick={() => setOpen(false)}>
              Cancel
            </button>
          </div>
          {error && (
            <p className="edit-error" role="alert">
              {error}
            </p>
          )}
        </form>
      )}
    </div>
  );
}
