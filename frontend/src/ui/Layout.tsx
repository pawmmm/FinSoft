// The building blocks every page uses, so pages look and behave the same: a page header (eyebrow, title, a short
// factual line, and a figure or tools on the right), cards (Section) with one header style, and the loading, error
// and empty states. Pages compose these instead of laying out their own.
import { type ReactNode } from "react";

export function Page({
  title,
  eyebrow,
  meta,
  aside,
  children,
  className = "",
}: {
  title: ReactNode;
  /** Small label above the title (the book, the account's group) */
  eyebrow?: ReactNode;
  /** One short factual line under the title (a date, a count), never an explanation */
  meta?: ReactNode;
  /** Right side of the header: a figure (Figure) or tools */
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={`page ${className}`}>
      <header className="page-head">
        <div className="page-head-text">
          {eyebrow && <div className="eyebrow">{eyebrow}</div>}
          <h1>{title}</h1>
          {meta && <div className="page-meta">{meta}</div>}
        </div>
        {aside && <div className="page-head-aside">{aside}</div>}
      </header>
      {children}
    </div>
  );
}

/** A headline figure on the right of a page header: "Net worth $2.6M" */
export function Figure({ label, value, note, className = "" }: { label: string; value: ReactNode; note?: ReactNode; className?: string }) {
  return (
    <div className={`figure ${className}`}>
      <span>{label}</span>
      <strong>{value}</strong>
      {note && <small className="figure-note">{note}</small>}
    </div>
  );
}

export function Count({ n }: { n: number }) {
  return <span className="count">{n}</span>;
}

/** A card: header (title, count, one short line, tools on the right) and its content. ``flush`` lets a table reach the
 * card's edges. ``collapsible`` makes the header open and close the content. */
export function Section({
  title,
  count,
  meta,
  tools,
  children,
  label,
  flush = false,
  collapsible,
  className = "",
}: {
  title: ReactNode;
  count?: number;
  meta?: ReactNode;
  tools?: ReactNode;
  children?: ReactNode;
  label?: string;
  flush?: boolean;
  collapsible?: { open?: boolean };
  className?: string;
}) {
  const head = (
    <>
      <div className="card-head-text">
        <h2>
          {title}
          {count != null && <Count n={count} />}
        </h2>
        {meta && <p>{meta}</p>}
      </div>
      {tools && <div className="card-tools">{tools}</div>}
    </>
  );
  const aria = label ?? (typeof title === "string" ? title : undefined);
  if (collapsible)
    return (
      <section className={`card ${flush ? "flush" : ""} ${className}`} aria-label={aria}>
        <details open={collapsible.open}>
          <summary className="card-head">{head}</summary>
          <div className="card-body">{children}</div>
        </details>
      </section>
    );
  return (
    <section className={`card ${flush ? "flush" : ""} ${className}`} aria-label={aria}>
      <header className="card-head">{head}</header>
      {children != null && <div className="card-body">{children}</div>}
    </section>
  );
}

export function Loading({ text = "Loading…" }: { text?: string }) {
  return (
    <div className="state" role="status">
      <span className="spinner" />
      {text}
    </div>
  );
}

export function Problem({ title = "Unable to load this page", message, children }: { title?: string; message?: string; children?: ReactNode }) {
  return (
    <div className="state" role="alert">
      <h2>{title}</h2>
      {message && <p>{message}</p>}
      {children}
    </div>
  );
}

/** Nothing to show inside a card */
export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty-state">{children}</p>;
}
