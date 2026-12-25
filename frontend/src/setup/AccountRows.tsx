// Accounts entered by hand at set-up: a name, what it is and, if wanted, today's balance.
export type AccountKind = { id: string; name: string; owed: boolean };
export type AccountRow = { key: number; name: string; kind: string; balance: string };

let next = 0;
export const newRow = (): AccountRow => ({ key: next++, name: "", kind: "bank", balance: "" });

/** Rows with a name, as the server takes them */
export const accountAnswers = (rows: AccountRow[]) =>
  rows
    .filter((r) => r.name.trim())
    .map((r) => {
      const balance = r.balance.replace(/[$,\s]/g, "");
      return { name: r.name.trim(), kind: r.kind, ...(balance ? { balance } : {}) };
    });

export function AccountRows({
  label,
  rows,
  kinds,
  onChange,
}: {
  label: string;
  rows: AccountRow[];
  kinds: AccountKind[];
  onChange: (rows: AccountRow[]) => void;
}) {
  const set = (key: number, change: Partial<AccountRow>) => onChange(rows.map((r) => (r.key === key ? { ...r, ...change } : r)));
  return (
    <fieldset className="setup-accounts" aria-label={label}>
      <legend>{label}</legend>
      {rows.map((r, i) => (
        <div className="setup-account" key={r.key}>
          <input
            aria-label={`${label}: name ${i + 1}`}
            placeholder="e.g. Checking"
            value={r.name}
            maxLength={80}
            onChange={(e) => set(r.key, { name: e.target.value })}
          />
          <select aria-label={`${label}: kind ${i + 1}`} value={r.kind} onChange={(e) => set(r.key, { kind: e.target.value })}>
            {kinds.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name}
              </option>
            ))}
          </select>
          <input
            aria-label={`${label}: balance ${i + 1}`}
            placeholder={kinds.find((k) => k.id === r.kind)?.owed ? "Owed today (optional)" : "Balance today (optional)"}
            inputMode="decimal"
            pattern="\s*-?\$?[0-9,]+(\.[0-9]{1,2})?\s*"
            title="Dollars and cents, e.g. 1,250.00"
            value={r.balance}
            onChange={(e) => set(r.key, { balance: e.target.value })}
          />
          <button
            type="button"
            className="link-button"
            aria-label={`${label}: remove ${i + 1}`}
            onClick={() => onChange(rows.filter((x) => x.key !== r.key))}
          >
            Remove
          </button>
        </div>
      ))}
      <button type="button" className="link-button" onClick={() => onChange([...rows, newRow()])}>
        {rows.length ? "Add another account" : "Add an account"}
      </button>
    </fieldset>
  );
}
