// Report periods: presets resolved to inclusive start and end days on this computer's calendar. The choice lives in the
// URL (?period=ytd, or ?period=custom&start=…&end=…) so a report can be bookmarked and shared between pages.
import { useSearchParams } from "react-router";

export const PERIODS = [
  { id: "mtd", label: "Month to date" },
  { id: "ytd", label: "Year to date" },
  { id: "1d", label: "Last 1 day" },
  { id: "7d", label: "Last 7 days" },
  { id: "1m", label: "Last 1 month" },
  { id: "3m", label: "Last 3 months" },
  { id: "6m", label: "Last 6 months" },
  { id: "12m", label: "Last 12 months" },
  { id: "3y", label: "Last 3 years" },
  { id: "5y", label: "Last 5 years" },
  { id: "last-month", label: "Last month" },
  { id: "last-year", label: "Last year" },
  { id: "custom", label: "Custom" },
] as const;
export type PeriodId = (typeof PERIODS)[number]["id"];
export type Period = { id: PeriodId; start: string; end: string };

const pad = (n: number) => String(n).padStart(2, "0");
const iso = (y: number, m: number, d: number) => `${y}-${pad(m)}-${pad(d)}`;
const daysIn = (y: number, m: number) => new Date(Date.UTC(y, m, 0)).getUTCDate();

/** Today on this computer's calendar, YYYY-MM-DD */
export function today(): string {
  const now = new Date();
  return iso(now.getFullYear(), now.getMonth() + 1, now.getDate());
}

/** The same day ``months`` months earlier (the month's last day when it is shorter) */
export function monthsBefore(day: string, months: number): string {
  let [y, m] = day.split("-").map(Number);
  const d = Number(day.slice(8, 10));
  m -= months;
  while (m < 1) {
    y -= 1;
    m += 12;
  }
  return iso(y, m, Math.min(d, daysIn(y, m)));
}

/** The day ``days`` days after ``day`` (before it when negative) */
export function daysAfter(day: string, days: number): string {
  const [y, m, d] = day.split("-").map(Number);
  const next = new Date(Date.UTC(y, m - 1, d + days));
  return iso(next.getUTCFullYear(), next.getUTCMonth() + 1, next.getUTCDate());
}

export const dayAfter = (day: string) => daysAfter(day, 1);

/** The days a preset covers, ending today (or with the last month or year). "Last 3 months": the three months
 * through today, starting the day after the same day three months ago. */
export function resolve(id: PeriodId, day = today()): { start: string; end: string } {
  const y = Number(day.slice(0, 4));
  const m = Number(day.slice(5, 7));
  const back = (months: number) => ({ start: dayAfter(monthsBefore(day, months)), end: day });
  switch (id) {
    case "ytd":
      return { start: iso(y, 1, 1), end: day };
    case "1d":
      return { start: day, end: day };
    case "7d":
      return { start: daysAfter(day, -6), end: day };
    case "1m":
      return back(1);
    case "3m":
      return back(3);
    case "6m":
      return back(6);
    case "12m":
      return back(12);
    case "3y":
      return back(36);
    case "5y":
      return back(60);
    case "last-month": {
      const [ly, lm] = m === 1 ? [y - 1, 12] : [y, m - 1];
      return { start: iso(ly, lm, 1), end: iso(ly, lm, daysIn(ly, lm)) };
    }
    case "last-year":
      return { start: iso(y - 1, 1, 1), end: iso(y - 1, 12, 31) };
    default:
      return { start: iso(y, m, 1), end: day };
  }
}

const DAY = /^\d{4}-\d{2}-\d{2}$/;

/** The period in the URL, else ``fallback`` */
export function usePeriod(fallback: PeriodId = "mtd"): [Period, (next: Partial<Period>) => void] {
  const [params, setParams] = useSearchParams();
  const raw = params.get("period");
  const id: PeriodId = PERIODS.some((p) => p.id === raw) ? (raw as PeriodId) : fallback;
  let period: Period = { id, ...resolve(id) };
  if (id === "custom") {
    const start = params.get("start") ?? "";
    const end = params.get("end") ?? "";
    const preset = resolve(fallback);
    period = { id, start: DAY.test(start) ? start : preset.start, end: DAY.test(end) ? end : preset.end };
  }
  const set = (next: Partial<Period>) => {
    const p = new URLSearchParams(params);
    const nextId = next.id ?? period.id;
    p.set("period", nextId);
    if (nextId === "custom") {
      p.set("start", next.start ?? period.start);
      p.set("end", next.end ?? period.end);
    } else {
      p.delete("start");
      p.delete("end");
    }
    setParams(p, { replace: true });
  };
  return [period, set];
}

export const periodLabel = (id: PeriodId) => PERIODS.find((p) => p.id === id)?.label ?? id;
