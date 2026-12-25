// Click-to-edit text, the one way a name, description or memo is changed: the value is shown as text; a click opens an
// input with Save and Cancel (Enter saves, Escape cancels). An empty value shows a faint placeholder to click.
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

export function EditText({
  value,
  label,
  placeholder = "Add",
  maxLength = 200,
  required = false,
  onSave,
  className = "",
  list,
}: {
  value: string;
  /** What is being edited, e.g. "Account name" — the input's label */
  label: string;
  placeholder?: string;
  maxLength?: number;
  required?: boolean;
  onSave: (value: string) => Promise<unknown>;
  className?: string;
  /** A datalist's id: suggestions while typing (e.g. the book's payees) */
  list?: string;
}) {
  const client = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(value);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  if (!editing)
    return (
      <button
        type="button"
        className={`edit-value ${value ? "" : "empty"} ${className}`}
        title={value ? `${value} — click to change` : `${placeholder}`}
        aria-label={`${label}: ${value || "none"}. Change`}
        onClick={() => {
          setText(value);
          setError("");
          setEditing(true);
        }}
      >
        {value || placeholder}
      </button>
    );
  const save = async () => {
    if (text.trim() === value.trim()) return setEditing(false);
    setBusy(true);
    setError("");
    try {
      await onSave(text.trim());
      await client.invalidateQueries();
      setEditing(false);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      className="edit-form"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <input
        aria-label={label}
        value={text}
        maxLength={maxLength}
        list={list}
        autoFocus
        onFocus={(e) => e.target.select()}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setEditing(false);
        }}
      />
      <button type="submit" className="edit-save" disabled={busy || (required && !text.trim())}>
        {busy ? "Saving…" : "Save"}
      </button>
      <button type="button" className="edit-cancel" onClick={() => setEditing(false)}>
        Cancel
      </button>
      {error && (
        <span className="edit-error" role="alert">
          {error}
        </span>
      )}
    </form>
  );
}
