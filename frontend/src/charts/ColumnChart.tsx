// Monthly columns: bars for one or more series (stacked up/down from zero or side by side) and an
// optional line. One y-axis. Hover a month for its values; with ``onSelect`` a click (or Enter) on a month opens it.
import { useState, type KeyboardEvent } from "react";
import { money } from "../api";
import {
  barPath,
  compactMoney,
  monthLabel,
  num,
  ticks,
  useWidth,
} from "./scale";

export type ColumnSeries = { key: string; name: string; color: string };

type Props = {
  rows: Record<string, string>[]; // each row has "month" plus one exact string per series key
  bars: ColumnSeries[];
  layout: "diverging" | "grouped"; // diverging: bars rise or fall from zero in one column
  line?: ColumnSeries;
  height?: number;
  label: string;
  /** Called with a month's row when it is clicked or activated from the keyboard */
  onSelect?: (row: Record<string, string>) => void;
  /** What a click opens, for the month's accessible name ("net worth change") */
  selectHint?: string;
};

export function ColumnChart({
  rows,
  bars,
  layout,
  line,
  height = 260,
  label,
  onSelect,
  selectHint,
}: Props) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const pad = { top: 12, right: 12, bottom: 26, left: 56 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const values = rows.flatMap((r) => [
    ...bars.map((b) => num(r[b.key])),
    ...(line ? [num(r[line.key])] : []),
  ]);
  const scale = ticks(Math.min(0, ...values), Math.max(0, ...values));
  const lo = scale[0];
  const hi = scale[scale.length - 1];
  const y = (v: number) => pad.top + ((hi - v) / (hi - lo || 1)) * plotH;
  const band = plotW / Math.max(rows.length, 1);
  const groups = layout === "grouped" ? bars.length : 1;
  const gap = band >= 8 ? 2 : 0;
  const barW = Math.max(
    1,
    Math.min(24, (band * 0.7 - gap * (groups - 1)) / groups),
  );
  const groupW = barW * groups + gap * (groups - 1);
  const every = Math.max(
    1,
    Math.ceil(rows.length / Math.max(1, Math.floor(plotW / 64))),
  );
  const yearOnly = every >= 12;
  const lineD = line
    ? rows
        .map(
          (r, i) =>
            `${i ? "L" : "M"}${pad.left + band * (i + 0.5)},${y(num(r[line.key]))}`,
        )
        .join("")
    : "";
  const tip = hover == null ? null : rows[hover];
  const tipLeft =
    hover == null
      ? 0
      : Math.min(Math.max(pad.left + band * (hover + 0.5), 90), width - 90);

  return (
    <div className="chart" ref={ref}>
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={label}
        onMouseLeave={() => setHover(null)}
      >
        {scale.map((t) => (
          <g key={t}>
            <line
              x1={pad.left}
              x2={width - pad.right}
              y1={y(t)}
              y2={y(t)}
              className={t === 0 ? "axis-zero" : "grid"}
            />
            <text
              x={pad.left - 8}
              y={y(t)}
              dy="0.32em"
              textAnchor="end"
              className="tick"
            >
              {compactMoney(t)}
            </text>
          </g>
        ))}
        {rows.map((r, i) => {
          const x0 = pad.left + band * i + (band - groupW) / 2;
          return (
            <g key={r.month} opacity={hover == null || hover === i ? 1 : 0.45}>
              {bars.map((b, j) => {
                const x = layout === "grouped" ? x0 + j * (barW + gap) : x0;
                return (
                  <path
                    key={b.key}
                    d={barPath(x, barW, y(0), y(num(r[b.key])))}
                    fill={b.color}
                  />
                );
              })}
              {i % every === 0 && (
                <text
                  x={pad.left + band * (i + 0.5)}
                  y={height - 8}
                  textAnchor="middle"
                  className="tick"
                >
                  {yearOnly ? r.month.slice(0, 4) : monthLabel(r.month)}
                </text>
              )}
            </g>
          );
        })}
        {line && (
          <>
            <path
              d={lineD}
              fill="none"
              stroke={line.color}
              strokeWidth={2}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
            {rows.length > 0 && (
              <circle
                cx={pad.left + band * (rows.length - 0.5)}
                cy={y(num(rows[rows.length - 1][line.key]))}
                r={4}
                fill={line.color}
                stroke="#fff"
                strokeWidth={2}
              />
            )}
            {hover != null && (
              <circle
                cx={pad.left + band * (hover + 0.5)}
                cy={y(num(rows[hover][line.key]))}
                r={4}
                fill={line.color}
                stroke="#fff"
                strokeWidth={2}
              />
            )}
          </>
        )}
        {hover != null && (
          <line
            x1={pad.left + band * (hover + 0.5)}
            x2={pad.left + band * (hover + 0.5)}
            y1={pad.top}
            y2={pad.top + plotH}
            className="crosshair"
          />
        )}
        {rows.map((r, i) => (
          <rect
            key={r.month}
            x={pad.left + band * i}
            y={pad.top}
            width={band}
            height={plotH}
            fill="transparent"
            onMouseEnter={() => setHover(i)}
            {...(onSelect && {
              className: "chart-hit",
              role: "link",
              tabIndex: 0,
              "aria-label": `${monthLabel(r.month)}${selectHint ? `: open the ${selectHint}` : ""}`,
              onClick: () => onSelect(r),
              onFocus: () => setHover(i),
              onBlur: () => setHover(null),
              onKeyDown: (e: KeyboardEvent) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onSelect(r);
                }
              },
            })}
          />
        ))}
      </svg>
      {tip && (
        <div className="chart-tip" style={{ left: tipLeft }}>
          <strong>{monthLabel(tip.month)}</strong>
          {[...bars, ...(line ? [line] : [])].map((s) => (
            <div key={s.key}>
              <i
                style={{ background: s.color }}
                className={s === line ? "key-line" : ""}
              />
              {s.name}
              <b>{money(tip[s.key], 0)}</b>
            </div>
          ))}
          {onSelect && selectHint && <small className="chart-tip-hint">Click for the {selectHint}</small>}
        </div>
      )}
    </div>
  );
}

export function Legend({
  items,
}: {
  items: (ColumnSeries & { line?: boolean })[];
}) {
  return (
    <div className="legend">
      {items.map((s) => (
        <span key={s.key}>
          <i
            style={{ background: s.color }}
            className={s.line ? "key-line" : ""}
          />
          {s.name}
        </span>
      ))}
    </div>
  );
}
