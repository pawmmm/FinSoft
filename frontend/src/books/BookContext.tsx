// The selected book lives in the URL (/b/:book/...). The last choice is remembered for "/".
import { useEffect } from "react";
import { Navigate, useLocation, useNavigate, useParams } from "react-router";
import { useBooks } from "./api";

const LAST_BOOK = "finsoft.book";

export function rememberedBook(): string {
  try {
    return localStorage.getItem(LAST_BOOK) || "personal";
  } catch {
    return "personal";
  }
}

export function useBookId(): string | null {
  const location = useLocation();
  const match = /^\/b\/([^/]+)/.exec(location.pathname);
  const book = match ? decodeURIComponent(match[1]) : null;
  useEffect(() => {
    if (!book) return;
    try {
      localStorage.setItem(LAST_BOOK, book);
    } catch {
      /* storage unavailable */
    }
  }, [book]);
  return book;
}

export function useBook() {
  const { book = "personal" } = useParams();
  const books = useBooks();
  return { id: book, book: books.data?.find((b) => b.id === book), books };
}

export const bookPath = (book: string, rest = "") =>
  `/b/${encodeURIComponent(book)}${rest}`;

export function RedirectToBook({ sub = "" }: { sub?: string }) {
  return <Navigate to={bookPath(rememberedBook(), sub)} replace />;
}

export function BookSelector() {
  const current = useBookId() ?? rememberedBook();
  const books = useBooks();
  const navigate = useNavigate();
  const location = useLocation();
  const page = /^\/b\/[^/]+(\/(sources|categories|accounts|rules|questions|purchases|invoices|bills|reports|reports\/income-expense|reports\/net-worth-change|reports\/capital-gains))$/.exec(location.pathname)?.[1] ?? "";   // stay on the same page
  const personal = books.data?.filter((b) => b.kind === "personal") ?? [];
  const companies = books.data?.filter((b) => b.kind === "company") ?? [];
  return (
    <label className="book-selector">
      <span>Books</span>
      <select
        value={current}
        onChange={(e) => navigate(bookPath(e.target.value, page))}
        disabled={!books.data}
        aria-label="Books"
      >
        {!books.data && <option value={current}>Loading…</option>}
        {personal.length > 0 && (
          <optgroup label="Personal">
            {personal.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}
              </option>
            ))}
          </optgroup>
        )}
        {companies.length > 0 && (
          <optgroup label="Companies">
            {companies.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}
              </option>
            ))}
          </optgroup>
        )}
      </select>
    </label>
  );
}
