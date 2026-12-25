// Typed access to the statements API: income vs. expenses (with payees and transactions), P&L and balance sheet.
import { useQuery } from "@tanstack/react-query";
import { get } from "../api";

export type CategoryRow = {
  category: string;
  id: string | null;
  amount: string;
  share: string | null;
  accounts: string[];
  /** What was posted to the category itself when it also has sub-categories */
  own?: string | null;
  subcategories: { category: string; id: string; name: string; amount: string; included?: boolean; per_month?: string | null; per_year?: string | null }[];
  /** Saved reports: whether the row counts in the totals, its amount before parts were turned off, and whether
   * what was posted to the category itself counts */
  included?: boolean;
  full?: string;
  own_included?: boolean;
  /** Saved reports: the amount over the period's months (and of what was posted to the category itself) */
  per_month?: string | null;
  own_per_month?: string | null;
  per_year?: string | null;
  own_per_year?: string | null;
};
/** One side of income vs. expenses; saved reports add the total per month and per year */
export type Side = { total: string; rows: CategoryRow[]; per_month?: string | null; per_year?: string | null };
export type IncomeExpense = {
  book: string;
  start: string;
  end: string;
  income: Side;
  expenses: Side;
  net: string;
};
export type GroupRow = { key: string | null; amount: string; count: number; first: string; last: string };
export type Groups = { start: string; end: string; by: "payee" | "asset"; total: string; groups: GroupRow[] };
export type CategoryTransaction = {
  entry_id: string;
  line_id: string;
  date: string;
  payee: string | null;
  memo: string | null;
  accounts: string | null;
  account_id: string | null;
  assets: string | null;
  category_id: string;
  category: string;
  amount: string;
};
export type CategoryTransactions = { start: string; end: string; by: "payee" | "asset"; total: string; transactions: CategoryTransaction[] };

export type StatementRow = {
  id: string;
  name: string;
  amount: string;
  accounts: string[];
  own?: string | null;
  children?: StatementRow[];
  system?: boolean;
  financial?: boolean;
  inactive?: boolean;
  computed?: boolean;
};
export type PnlBlock =
  | { kind: "section"; id: string; name: string; total: string; rows: StatementRow[] }
  | { kind: "subtotal"; id: string; name: string; amount: string };
export type ProfitAndLoss = {
  book: string;
  start: string;
  end: string;
  blocks: PnlBlock[];
  income: string;
  expenses: string;
  net_income: string;
};

export type SheetNode = { id: string; name: string; total: string; children?: SheetNode[]; accounts?: StatementRow[] };
export type BalanceSheet = {
  book: string;
  date: string;
  fiscal_year_start: string | null;
  tree: SheetNode[];
  total_assets: string;
  total_liabilities: string;
  total_equity: string;
  total_liabilities_and_equity: string;
  balanced: boolean;
};

const base = (book: string) => `/books/${encodeURIComponent(book)}/statements`;
const range = (start: string, end: string) => `start=${start}&end=${end}`;
const accountParams = (accounts: string[]) => accounts.map((a) => `account=${encodeURIComponent(a)}`).join("&");

/** A saved report: a title and the income and expense categories it adds up (a top-level one with its sub-categories) */
export type SavedReportDefinition = { id: string; title: string; categories: string[] };
export type SavedReport = IncomeExpense & {
  id: string;
  title: string;
  categories: { id: string; category: string }[];
  /** Parts turned off for this view: category ids, or "<category id>:own" */
  exclude: string[];
  /** The period's length in months, and the net over it (each side has its own per_month) */
  months: string;
  /** The same to 12 decimal places, to work out simulated entries' amounts for the period */
  months_exact: string;
  net_per_month: string | null;
  net_per_year: string | null;
};

export const useSavedReports = (book: string) =>
  useQuery({
    queryKey: ["books", book, "saved-reports"],
    queryFn: () => get<{ reports: SavedReportDefinition[] }>(`/books/${encodeURIComponent(book)}/saved-reports`),
  });

export const useSavedReport = (book: string, report: string, start: string, end: string, exclude: string[] = []) =>
  useQuery({
    queryKey: ["books", book, "saved-reports", report, start, end, exclude],
    queryFn: () =>
      get<SavedReport>(
        `/books/${encodeURIComponent(book)}/saved-reports/${encodeURIComponent(report)}?${range(start, end)}` +
          exclude.map((e) => `&exclude=${encodeURIComponent(e)}`).join(""),
      ),
    placeholderData: (previous) => previous,
  });

export const useIncomeExpense = (book: string, start: string, end: string) =>
  useQuery({
    queryKey: ["books", book, "statements", "income-expense", start, end],
    queryFn: () => get<IncomeExpense>(`${base(book)}/income-expense?${range(start, end)}`),
    placeholderData: (previous) => previous,
  });

export const useGroups = (book: string, accounts: string[], start: string, end: string) =>
  useQuery({
    queryKey: ["books", book, "statements", "groups", accounts, start, end],
    queryFn: () => get<Groups>(`${base(book)}/income-expense/groups?${range(start, end)}&${accountParams(accounts)}`),
  });

export const useCategoryTransactions = (book: string, accounts: string[], key: string | null, start: string, end: string) =>
  useQuery({
    queryKey: ["books", book, "statements", "transactions", accounts, key, start, end],
    queryFn: () =>
      get<CategoryTransactions>(
        `${base(book)}/income-expense/transactions?${range(start, end)}&${accountParams(accounts)}&` +
          (key == null ? "blank=true" : `key=${encodeURIComponent(key)}`),
      ),
  });

export const useProfitAndLoss = (book: string, start: string, end: string) =>
  useQuery({
    queryKey: ["books", book, "statements", "profit-and-loss", start, end],
    queryFn: () => get<ProfitAndLoss>(`${base(book)}/profit-and-loss?${range(start, end)}`),
    placeholderData: (previous) => previous,
  });

export const useBalanceSheet = (book: string, day: string) =>
  useQuery({
    queryKey: ["books", book, "statements", "balance-sheet", day],
    queryFn: () => get<BalanceSheet>(`${base(book)}/balance-sheet?date=${day}`),
    placeholderData: (previous) => previous,
  });

export type MarketItem = {
  id: string;
  name: string;
  kind: "asset" | "account";
  amount: string;
  start_value: string;
  end_value: string;
  moved: string;
  accounts: { id: string; name: string }[];
};
export type TransferRow = { id: string | null; name: string; amount: string; count: number | null };
export type NetWorthPart =
  | { id: string; name: string; kind: "categories"; side: "income" | "expenses"; amount: string; rows: CategoryRow[] }
  | { id: string; name: string; kind: "market"; amount: string; rows: MarketItem[] }
  | { id: string; name: string; kind: "transfers"; amount: string; rows: TransferRow[] };
export type NetWorthChange = {
  book: string;
  start: string;
  end: string;
  start_net_worth: string;
  end_net_worth: string;
  change: string;
  parts: NetWorthPart[];
};
export type TransferTransactions = {
  total: string;
  transactions: {
    entry_id: string;
    line_id: string;
    date: string;
    payee: string | null;
    memo: string | null;
    account_id: string | null;
    account: string | null;
    amount: string;
  }[];
};

export const useNetWorthChange = (book: string, start: string, end: string) =>
  useQuery({
    queryKey: ["books", book, "statements", "net-worth-change", start, end],
    queryFn: () => get<NetWorthChange>(`${base(book)}/net-worth-change?${range(start, end)}`),
    placeholderData: (previous) => previous,
  });

export const useNetWorthTransfers = (book: string, account: string, start: string, end: string) =>
  useQuery({
    queryKey: ["books", book, "statements", "net-worth-transfers", account, start, end],
    queryFn: () =>
      get<TransferTransactions>(`${base(book)}/net-worth-change/transfers?${range(start, end)}&account=${encodeURIComponent(account)}`),
  });

export type GainLot = { acquired_on: string; quantity: string; cost: string | null; proceeds: string | null; gain: string | null };
export type GainSale = {
  entry_id: string;
  date: string;
  account_id: string;
  account: string;
  retirement: boolean;
  kind: string;
  payee: string | null;
  memo: string | null;
  quantity: string;
  proceeds: string | null;
  cost: string | null;
  gain: string | null;
  lots: GainLot[];
};
export type GainAsset = {
  id: string;
  name: string;
  quantity: string;
  proceeds: string;
  cost: string;
  gain: string;
  unknown: number;
  sales: GainSale[];
};
export type CapitalGains = {
  book: string;
  start: string;
  end: string;
  retirement: boolean;
  has_retirement: boolean;
  summary: { short: string; long: string; unknown: string; total: string };
  sections: { id: "short" | "long" | "unknown"; name: string; total: string; itemized: string; not_itemized: string; assets: GainAsset[] }[];
  not_itemized: {
    account_id: string;
    name: string;
    section: string;
    amount: string;
    items: { entry_id: string; date: string; payee: string | null; memo: string | null; amount: string }[];
  }[];
};

export const useCapitalGains = (book: string, start: string, end: string, retirement: boolean) =>
  useQuery({
    queryKey: ["books", book, "statements", "capital-gains", start, end, retirement],
    queryFn: () => get<CapitalGains>(`${base(book)}/capital-gains?${range(start, end)}${retirement ? "&retirement=true" : ""}`),
    placeholderData: (previous) => previous,
  });
