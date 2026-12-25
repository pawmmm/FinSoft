// Typed access to the books API: books, the account tree, snapshots and reports.
import { useQuery } from "@tanstack/react-query";
import { get } from "../api";
import type { WalletAddress } from "../crypto/Addresses";

export type Book = {
  id: string;
  name: string;
  kind: "personal" | "company";
  owners: string[];
};

export type TreeAccount = {
  id: string;
  name: string;
  kind: string;
  owner: string | null;
  closed: boolean;
  balance: string | null;
  unpriced: string[];
  children?: TreeAccount[];
  /** With children: the account alone, before them (e.g. the equipment's cost) */
  own_balance?: string | null;
};
export type TreeSubgroup = {
  id: string;
  name: string;
  balance: string;
  accounts: TreeAccount[];
};
export type TreeGroup = {
  id: string;
  name: string;
  balance: string;
  subgroups: TreeSubgroup[];
};
export type AccountTree = {
  book: string;
  as_of: string;
  net_worth: string;
  groups: TreeGroup[];
};

export type SnapshotHolding = {
  asset_id: string;
  symbol: string | null;
  name: string | null;
  kind: "cash" | "security" | "crypto";
  asset_class: string;
  units: string;
  price: string | null;
  price_day: string | null;
  price_source: string | null;
  value: string | null;
  basis: string | null;
  gain: string | null;
  /** Gain as a percentage of cost basis (null without a positive basis) */
  gain_pct: string | null;
  share: string | null;
  accounts: string[] | null;
  chains:
    { chain: string | null; units: string; value: string | null }[] | null;
};
export type PositionMark = {
  as_of: string;
  value: string | null;
  method: string;
  source: string | null;
  rationale: string | null;
  inputs?: Record<string, unknown> | null;
};
export type PositionRow = {
  id: string;
  name: string;
  name_at_investment: string | null;
  vehicle: string | null;
  holder: string | null;
  kind: "company" | "fund" | "fees";
  status: string;
  invested_on: string;
  exited_on: string | null;
  invested: string | null;
  distributions: string | null;
  value: string | null;
  multiple: string | null;
  mark: { as_of: string; method: string; source: string | null; rationale: string | null } | null;
  marks: PositionMark[];
  year_ends: Record<string, string | null>;
  details: Record<string, unknown> | null;
};
export type AccountPositions = {
  rows: PositionRow[];
  totals: { invested: string | null; distributions: string | null; value: string | null; year_ends: Record<string, string | null> };
  years: string[];
};
export type AccountSnapshot = {
  book: string;
  as_of: string;
  account: {
    id: string;
    name: string;
    kind: string;
    owner: string | null;
    closed: boolean;
    group: string;
    subgroup: string;
    subgroup_name: string;
    register: string | null;
    addresses: WalletAddress[] | null;
    /** A company the owners own: its own book */
    company_book?: string | null;
    /** A property account: its value can be set (posted as a revaluation entry) */
    valuable?: boolean;
  };
  value: string;
  unpriced: string[];
  holdings: SnapshotHolding[];
  history: { day: string; value: string }[];
  members:
    | {
        id: string;
        name: string;
        balance: string | null;
        addresses: WalletAddress[];
      }[]
    | null;
  data_through: string | null;
  positions?: AccountPositions | null;
};

type ReportBase = {
  id: string;
  title: string;
  book: string;
  as_of: string;
};
export type NetWorthReport = ReportBase & {
  rows: {
    month: string;
    day: string;
    assets: string;
    liabilities: string;
    net_worth: string;
  }[];
  available_months: number;
};
export type IncomeExpenseReport = ReportBase & {
  rows: { month: string; income: string; expenses: string; net: string }[];
  income_categories: string[];
};
export type PartsReport = ReportBase & {
  total: string;
  parts: {
    id: string;
    name: string;
    amount: string;
    share: string | null;
    negative: boolean;
  }[];
};

type Period = { id: string; start: string; end: string };
export type NetWorthDriversReport = ReportBase & {
  periods: (Period & {
    start_net_worth: string;
    end_net_worth: string;
    change: string;
    drivers: { id: string; name: string; amount: string }[];
  })[];
};
export type TopExpensesReport = ReportBase & {
  periods: (Period & {
    total: string;
    categories: { id: string; category: string; amount: string; share: string | null }[];
  })[];
};

export const useBooks = () =>
  useQuery({
    queryKey: ["books"],
    queryFn: () => get<{ books: Book[] }>("/books").then((r) => r.books),
  });

export const useAccountTree = (book: string) =>
  useQuery({
    queryKey: ["books", book, "tree"],
    queryFn: () => get<AccountTree>(`/books/${book}/accounts`),
  });

export const useAccountSnapshot = (book: string, account: string) =>
  useQuery({
    queryKey: ["books", book, "snapshot", account],
    queryFn: () =>
      get<AccountSnapshot>(
        `/books/${book}/accounts/${encodeURIComponent(account)}/snapshot`,
      ),
  });

export function useReport<T>(book: string, report: string, months?: number) {
  const query = months === undefined ? "" : `?months=${months}`;
  return useQuery({
    queryKey: ["books", book, "report", report, months ?? null],
    queryFn: () => get<T>(`/books/${book}/reports/${report}${query}`),
    placeholderData: (previous) => previous,
  });
}
