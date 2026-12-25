// Click-to-edit choice with type-ahead: the value is shown as text; a click opens a search box over the options
// (grouped, sub-categories indented under their parent) with Save and Cancel. Type to filter, arrows to move, Enter
// to pick (and Enter again to save), Escape to cancel. The list floats above the page so table rows keep their height.
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

export type ChoiceOption = {
  id: string;
  /** Shown in the list (a sub-category shows only its own name, indented) */
  label: string;
  /** Shown once picked, and searched: e.g. "Auto: Fuel" */
  full: string;
  group: string;
  child?: boolean;
};

export function EditChoice({
  text,
  label,
  options,
  onOpen,
  onSave,
  amount,
}: {
  text: string;
  /** What is being chosen, e.g. "Category or account" */
  label: string;
  /** Loaded when the editor opens (undefined while loading) */
  options: ChoiceOption[] | undefined;
  onOpen?: () => void;
  onSave: (id: string) => Promise<unknown>;
  /** An amount shown after the value (a split's part) */
  amount?: string;
}) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<ChoiceOption | null>(null);
  const [active, setActive] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [box, setBox] = useState<{ top: number; left: number; width: number } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();

  const shown = useMemo(() => {
    const all = options ?? [];
    const q = query.trim().toLowerCase();
    if (!q || (picked && query === picked.full)) return all;
    const hit = (o: ChoiceOption) => o.full.toLowerCase().includes(q);
    // a parent stays in view when one of its sub-categories matches; a matching parent brings its sub-categories
    const out: ChoiceOption[] = [];
    for (let i = 0; i < all.length; i++) {
      const o = all[i];
      if (o.child) continue;
      let end = i + 1;
      while (end < all.length && all[end].child) end++;
      const kids = all.slice(i + 1, end);
      if (hit(o)) out.push(o, ...kids);
      else if (kids.some(hit)) out.push(o, ...kids.filter(hit));
    }
    return out;
  }, [options, query, picked]);

  const place = () => {
    const r = input.current?.getBoundingClientRect();
    if (r) setBox({ top: r.bottom + 4, left: r.left, width: Math.max(r.width + 140, 280) });
  };
  useLayoutEffect(() => {
    if (open) place();
  }, [open]);
  useEffect(() => {
    if (!open) return;
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [open]);
  useEffect(() => {
    list.current?.querySelector(`[data-index="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open)
    return (
      <button
        type="button"
        className="edit-value"
        title={`${text}${amount ? ` ${amount}` : ""} — click to change`}
        aria-label={`${label}: ${text}. Change`}
        onClick={() => {
          setQuery("");
          setPicked(null);
          setActive(0);
          setError("");
          setOpen(true);
          onOpen?.();
        }}
      >
        <span className="edit-text">{text}</span>
        {amount && <span className="edit-amount">{amount}</span>}
      </button>
    );

  const pick = (o: ChoiceOption) => {
    setPicked(o);
    setQuery(o.full);
  };
  const save = async () => {
    if (!picked) return;
    setBusy(true);
    setError("");
    try {
      await onSave(picked.id);
      await client.invalidateQueries();
      setOpen(false);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const listOpen = !(picked && query === picked.full);
  let lastGroup = "";
  return (
    <form
      className="edit-form"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <input
        ref={input}
        role="combobox"
        aria-label={label}
        aria-expanded={listOpen}
        aria-controls={`${id}-list`}
        aria-activedescendant={listOpen && shown[active] ? `${id}-${active}` : undefined}
        aria-autocomplete="list"
        placeholder={options ? "Type to search…" : "Loading…"}
        value={query}
        autoFocus
        onChange={(e) => {
          setQuery(e.target.value);
          setPicked(null);
          setActive(0);
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            setOpen(false);
          } else if (e.key === "ArrowDown") {
            e.preventDefault();
            setActive((a) => Math.min(a + 1, shown.length - 1));
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((a) => Math.max(a - 1, 0));
          } else if (e.key === "Enter" && listOpen) {
            e.preventDefault();
            if (shown[active]) pick(shown[active]);
          }
        }}
      />
      <button type="submit" className="edit-save" disabled={busy || !picked}>
        {busy ? "Saving…" : "Save"}
      </button>
      <button type="button" className="edit-cancel" onClick={() => setOpen(false)}>
        Cancel
      </button>
      {error && (
        <span className="edit-error" role="alert">
          {error}
        </span>
      )}
      {listOpen && box && (
        <ul ref={list} id={`${id}-list`} role="listbox" aria-label={label} className="choice-list" style={{ top: box.top, left: box.left, width: box.width }}>
          {shown.length === 0 && <li className="choice-none">{options ? "Nothing matches" : "Loading…"}</li>}
          {shown.map((o, i) => {
            const head = o.group !== lastGroup ? o.group : null;
            lastGroup = o.group;
            return [
              head && (
                <li key={`g-${head}`} className="choice-group" role="presentation">
                  {head}
                </li>
              ),
              <li
                key={o.id}
                id={`${id}-${i}`}
                data-index={i}
                role="option"
                aria-selected={i === active}
                className={`choice-option${o.child ? " child" : ""}${i === active ? " active" : ""}`}
                onMouseEnter={() => setActive(i)}
                onMouseDown={(e) => {
                  e.preventDefault();               // keep the focus in the search box
                  pick(o);
                }}
              >
                {o.label}
              </li>,
            ];
          })}
        </ul>
      )}
    </form>
  );
}
