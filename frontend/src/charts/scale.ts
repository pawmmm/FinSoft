// Geometry helpers. Numbers here only place marks; displayed values use the exact strings.
import { useEffect, useRef, useState } from "react";

export const SERIES = [
  "#2a78d6",
  "#eb6834",
  "#1baf7a",
  "#eda100",
  "#e87ba4",
  "#008300",
  "#6250d6",
  "#e34948",
  "#7d8a8c",
];
export const INK = "#183b3e";

export const num = (value: string | null | undefined) =>
  value == null ? 0 : Number(value);

/** Round tick values covering [min, max], always including zero. */
export function ticks(min: number, max: number, count = 5): number[] {
  const lo = Math.min(0, min);
  const hi = Math.max(0, max);
  if (hi === lo) return [0];
  const raw = (hi - lo) / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step =
    [1, 2, 2.5, 5, 10]
      .map((m) => m * power)
      .find((s) => (hi - lo) / s <= count) ?? power * 10;
  const out: number[] = [];
  for (let v = Math.floor(lo / step) * step; v <= hi + step * 1e-9; v += step)
    out.push(Math.round(v / step) * step);
  if (out[out.length - 1] < hi) out.push(out[out.length - 1] + step);
  return out;
}

/** $1.2M · $350K · $900 — for axes only. */
export function compactMoney(value: number): string {
  const sign = value < 0 ? "−" : "";
  const v = Math.abs(value);
  const fmt = (x: number, suffix: string) =>
    `${sign}$${Number(x.toFixed(x < 10 ? 1 : 0))}${suffix}`;
  if (v >= 1e9) return fmt(v / 1e9, "B");
  if (v >= 1e6) return fmt(v / 1e6, "M");
  if (v >= 1e3) return fmt(v / 1e3, "K");
  return `${sign}$${Math.round(v)}`;
}

export function monthLabel(month: string, withYear = true): string {
  const [y, m] = month.split("-").map(Number);
  const name = new Date(Date.UTC(y, m - 1, 1)).toLocaleString("en-US", {
    month: "short",
    timeZone: "UTC",
  });
  return withYear ? `${name} ${String(y).slice(2)}` : name;
}

/** Width of an element, kept current as it resizes. */
export function useWidth<T extends HTMLElement>(fallback = 640) {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(([entry]) =>
      setWidth(Math.max(240, Math.floor(entry.contentRect.width))),
    );
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Bar path with a 4px rounded data end and a square baseline end. */
export function barPath(
  x: number,
  w: number,
  base: number,
  end: number,
): string {
  const h = Math.abs(end - base);
  if (h < 0.5) return "";
  const r = Math.min(4, w / 2, h);
  if (end < base) {
    return `M${x},${base}V${end + r}Q${x},${end} ${x + r},${end}H${x + w - r}Q${x + w},${end} ${x + w},${end + r}V${base}Z`;
  }
  return `M${x},${base}V${end - r}Q${x},${end} ${x + r},${end}H${x + w - r}Q${x + w},${end} ${x + w},${end - r}V${base}Z`;
}
