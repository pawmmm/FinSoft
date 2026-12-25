// Ranked amounts as horizontal bars: one row per item, with its name and value written on the bar. Bars grow from a
// shared zero, to the right for positive amounts and to the left for negative ones (when any are negative).
import { Link } from "react-router";
import { money } from "../api";
import { num } from "./scale";

export type BarItem = {
  id: string;
  name: string;
  amount: string; // exact decimal string
  note?: string; // e.g. a share, shown after the value
  rest?: boolean; // the remainder of a ranked list ("Everything else"), drawn in a neutral color
  to?: string; // where the item's name links
};

const REST_COLOR = "#a9b8b3";

export function BarList({
  items,
  color,
  negativeColor = color,
  label,
}: {
  items: BarItem[];
  color: string;
  negativeColor?: string;
  label: string;
}) {
  const values = items.map((i) => num(i.amount));
  const hi = Math.max(0, ...values);
  const lo = Math.min(0, ...values);
  const span = hi - lo || 1;
  const zero = (-lo / span) * 100; // percent from the left where zero sits
  return (
    <ul className="bar-list" aria-label={label}>
      {items.map((item) => {
        const v = num(item.amount);
        const width = (Math.abs(v) / span) * 100;
        const left = v < 0 ? zero - width : zero;
        const fill = item.rest ? REST_COLOR : v < 0 ? negativeColor : color;
        return (
          <li
            key={item.id}
            title={`${item.name}: ${money(item.amount)}`}
            className={item.rest ? "rest" : undefined}
          >
            <span className="bar-list-track" aria-hidden="true">
              {lo < 0 && hi > 0 && (
                <i className="bar-list-zero" style={{ left: `${zero}%` }} />
              )}
              <b
                className={v < 0 ? "negative" : ""}
                style={{
                  left: `${left}%`,
                  width: `max(${width}%, 3px)`,
                  background: fill,
                }}
              />
            </span>
            {item.to ? (
              <Link className="bar-list-name" to={item.to}>
                {item.name}
              </Link>
            ) : (
              <span className="bar-list-name">{item.name}</span>
            )}
            <span className="bar-list-value">
              {money(item.amount, 0)}
              {item.note && <small>{item.note}</small>}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** A tile's headline amount, large, with what it covers beneath. */
export function BarListTotal({
  value,
  caption,
  title,
}: {
  value: string;
  caption: string;
  title?: string;
}) {
  return (
    <div className="bar-list-total" title={title}>
      <strong>{value}</strong>
      <span>{caption}</span>
    </div>
  );
}
