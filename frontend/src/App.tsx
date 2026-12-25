import { useEffect } from "react";
import { Link, NavLink, Route, Routes, useLocation } from "react-router";
import { forgetToken } from "./local-write";
import { useSession, useSessionActions } from "./session/session";
import { QuestionsPage, useQuestionCount } from "./questions/QuestionsPage";
import { RulesPage } from "./rules/RulesPage";
import { PayeesPage } from "./payees/PayeesPage";
import { SourcesPage } from "./sources/SourcesPage";
import { AccountsPage } from "./accounts/AccountsPage";
import { RegisterRedirect } from "./register/Register";
import { CategoriesPage } from "./categories/CategoriesPage";
import {
  BookSelector,
  bookPath,
  rememberedBook,
  RedirectToBook,
  useBookId,
} from "./books/BookContext";
import { AccountTree } from "./navigation/AccountTree";
import { HomePage } from "./home/HomePage";
import { AccountSnapshotPage } from "./snapshot/AccountSnapshotPage";
import { Problem } from "./ui/Layout";
import { ConnectedAppsPage, ConnectPage } from "./apps/Apps";
import { PurchasesPage } from "./purchases/PurchasesPage";
import { DocumentsPage } from "./documents/DocumentsPage";
import { ReportRoute, ReportsPage, SavedReportRoute } from "./reports/ReportsPage";

function QuestionsLink({ book }: { book: string }) {
  const open = useQuestionCount(book).data?.open ?? 0;
  return (
    <NavLink to={bookPath(book, "/questions")} className="topnav-link">
      Questions
      {open > 0 && (
        <span className="q-badge" aria-label={`${open} to answer`}>
          {open}
        </span>
      )}
    </NavLink>
  );
}

function SessionStatus() {
  const session = useSession().data;
  const { signOut } = useSessionActions();
  const user = session?.user;
  return (
    <div className="sidebar-bottom">
      <span className="status-dot" />
      <span className="sidebar-user">{user ? user.name : "This computer only"}</span>
      {user && (
        <button
          className="signout"
          onClick={async () => {
            forgetToken();
            await signOut();
          }}
        >
          Sign out
        </button>
      )}
    </div>
  );
}

/** The pages, always in view at the top */
function TopNav({ book }: { book: string }) {
  return (
    <nav className="topnav" aria-label="Pages">
      <NavLink to={bookPath(book)} className="topnav-link" end>
        Home
      </NavLink>
      <NavLink to={bookPath(book, "/accounts")} className="topnav-link" end>
        Accounts
      </NavLink>
      <NavLink to={bookPath(book, "/categories")} className="topnav-link">
        Categories
      </NavLink>
      <NavLink to={bookPath(book, "/payees")} className="topnav-link">
        Payees
      </NavLink>
      <NavLink to={bookPath(book, "/reports")} className="topnav-link">
        Reports
      </NavLink>
      <QuestionsLink book={book} />
      <NavLink to={bookPath(book, "/rules")} className="topnav-link">
        Match rules
      </NavLink>
      <NavLink to={bookPath(book, "/invoices")} className="topnav-link" title="What this book billed others">
        Invoices
      </NavLink>
      <NavLink to={bookPath(book, "/bills")} className="topnav-link" title="What this book was billed">
        Bills
      </NavLink>
      <NavLink to={bookPath(book, "/purchases")} className="topnav-link">
        Purchases
      </NavLink>
      <NavLink to={bookPath(book, "/sources")} className="topnav-link">
        Sources
      </NavLink>
      <NavLink to="/apps" className="topnav-link" title="AI agents and other apps connected to FinSoft">
        Apps
      </NavLink>
    </nav>
  );
}

function NotFound() {
  return (
    <Problem title="Unable to load this view" message="This page does not exist.">
      <Link to="/">Back to home</Link>
    </Problem>
  );
}

export default function App() {
  const location = useLocation();
  const book = useBookId() ?? rememberedBook();
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [location.pathname]);
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <BookSelector />
        <AccountTree book={book} />
        <SessionStatus />
      </aside>
      <div className="main-shell">
        <TopNav book={book} />
        <main>
          <Routes>
            <Route path="/" element={<RedirectToBook />} />
            <Route path="/b/:book" element={<HomePage />} />
            <Route
              path="/b/:book/accounts/:accountId"
              element={<AccountSnapshotPage />}
            />
            <Route path="/sources" element={<RedirectToBook sub="/sources" />} />
            <Route path="/b/:book/sources" element={<SourcesPage />} />
            <Route path="/questions" element={<RedirectToBook sub="/questions" />} />
            <Route path="/b/:book/questions" element={<QuestionsPage />} />
            <Route path="/rules" element={<RedirectToBook sub="/rules" />} />
            <Route path="/b/:book/rules" element={<RulesPage />} />
            <Route path="/purchases" element={<RedirectToBook sub="/purchases" />} />
            <Route path="/b/:book/purchases" element={<PurchasesPage />} />
            <Route path="/invoices" element={<RedirectToBook sub="/invoices" />} />
            <Route path="/b/:book/invoices" element={<DocumentsPage key="invoice" kind="invoice" />} />
            <Route path="/bills" element={<RedirectToBook sub="/bills" />} />
            <Route path="/b/:book/bills" element={<DocumentsPage key="bill" kind="bill" />} />
            <Route path="/b/:book/categories" element={<CategoriesPage />} />
            <Route path="/payees" element={<RedirectToBook sub="/payees" />} />
            <Route path="/b/:book/payees" element={<PayeesPage />} />
            <Route path="/reports" element={<RedirectToBook sub="/reports" />} />
            <Route path="/b/:book/reports" element={<ReportsPage />} />
            <Route path="/b/:book/reports/:report" element={<ReportRoute />} />
            <Route path="/b/:book/reports/saved/:saved" element={<SavedReportRoute />} />
            <Route path="/b/:book/accounts" element={<AccountsPage />} />
            <Route
              path="/b/:book/accounts/:accountId/register"
              element={<RegisterRedirect />}
            />
            <Route path="/apps" element={<ConnectedAppsPage />} />
            <Route path="/connect/:requestId" element={<ConnectPage />} />
            <Route path="*" element={<NotFound />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
