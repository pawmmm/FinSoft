// Rows of a table grouped by group and sub-group (Banking → Cash → accounts), the same on every page that lists
// accounts. A group is a section title with its total; a sub-group a tinted band with its total; the table's columns
// before and after the total column are left empty on those rows. Styles: table.grouped in style.css.
import { type ReactNode } from "react";

type Span = {
  /** Columns the name spans (the total goes in the next one) */
  span?: number;
  /** Empty columns after the total */
  after?: number;
};

export function GroupRow({ name, total, span = 1, after = 0 }: { name: ReactNode; total?: ReactNode } & Span) {
  return (
    <tr className="row-group">
      <th scope="rowgroup" colSpan={span}>
        {name}
      </th>
      <td className="numeric">{total}</td>
      {after > 0 && <td colSpan={after} />}
    </tr>
  );
}

export function SubgroupRow({ name, total, span = 1, after = 0 }: { name: ReactNode; total?: ReactNode } & Span) {
  return (
    <tr className="row-sub">
      <th scope="rowgroup" colSpan={span}>
        {name}
      </th>
      <td className="numeric">{total}</td>
      {after > 0 && <td colSpan={after} />}
    </tr>
  );
}

export function TotalRow({ name, total, span = 1, after = 0 }: { name: ReactNode; total: ReactNode } & Span) {
  return (
    <tr className="row-total">
      <th scope="row" colSpan={span}>
        {name}
      </th>
      <td className="numeric">{total}</td>
      {after > 0 && <td colSpan={after} />}
    </tr>
  );
}
