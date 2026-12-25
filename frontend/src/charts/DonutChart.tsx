// Parts of a whole: a donut with a legend table that carries each amount and share.
import { useState } from "react";
import { money } from "../api";
import { num, SERIES } from "./scale";

export type Part = {
  id: string;
  name: string;
  amount: string;
  share: string | null;
  negative: boolean;
};

export function DonutChart({
  parts,
  total,
  label,
}: {
  parts: Part[];
  total: string;
  label: string;
}) {
  const [hover, setHover] = useState<string | null>(null);
  // each part keeps its own color (by its place in the report), then the largest comes first
  const colored = parts
    .map((p, i) => ({ ...p, color: SERIES[i % SERIES.length] }))
    .sort((a, b) => num(b.amount) - num(a.amount));
  const shown = colored.filter((p) => num(p.amount) > 0);
  const sum = shown.reduce((s, p) => s + num(p.amount), 0);
  const size = 180;
  const r = 78;
  const thickness = 26;
  const c = size / 2;
  let angle = -Math.PI / 2;
  const arcs = shown.map((p) => {
    const sweep = sum ? (num(p.amount) / sum) * Math.PI * 2 : 0;
    const start = angle;
    angle += sweep;
    return { ...p, start, end: angle, sweep };
  });
  const point = (a: number, radius: number) =>
    `${c + radius * Math.cos(a)},${c + radius * Math.sin(a)}`;
  const arcPath = (start: number, end: number) => {
    if (end - start >= Math.PI * 2 - 1e-6) end = start + Math.PI * 2 - 1e-4;
    const large = end - start > Math.PI ? 1 : 0;
    const inner = r - thickness;
    return `M${point(start, r)}A${r},${r} 0 ${large} 1 ${point(end, r)}L${point(end, inner)}A${inner},${inner} 0 ${large} 0 ${point(start, inner)}Z`;
  };
  const focus = arcs.find((a) => a.id === hover);
  return (
    <div className="donut">
      <svg
        width={size}
        height={size}
        role="img"
        aria-label={label}
        onMouseLeave={() => setHover(null)}
      >
        {arcs.map((a) => (
          <path
            key={a.id}
            d={arcPath(a.start, a.end)}
            fill={a.color}
            stroke="#fff"
            strokeWidth={2}
            opacity={hover == null || hover === a.id ? 1 : 0.4}
            onMouseEnter={() => setHover(a.id)}
          />
        ))}
        <text x={c} y={c - 6} textAnchor="middle" className="donut-label">
          {focus ? focus.name : "Total"}
        </text>
        <text x={c} y={c + 14} textAnchor="middle" className="donut-value">
          {focus ? `${focus.share}%` : money(total, 0)}
        </text>
      </svg>
      <table className="donut-legend">
        <tbody>
          {colored.map((p) => (
            <tr
              key={p.id}
              className={hover === p.id ? "active" : ""}
              onMouseEnter={() => setHover(num(p.amount) > 0 ? p.id : null)}
              onMouseLeave={() => setHover(null)}
            >
              <td>
                <i
                  style={{
                    background: num(p.amount) > 0 ? p.color : "transparent",
                    borderColor: p.color,
                  }}
                />
                {p.name}
              </td>
              <td className="num">{money(p.amount, 0)}</td>
              <td className="num muted">
                {p.share ? `${p.share}%` : p.negative ? "negative" : "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
