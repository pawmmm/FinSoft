// Change what a transaction (or one line of a split) was posted against — a category, or another account of the same
// owner (a transfer) — by clicking it in the register: a type-ahead over spending and income categories (sub-categories
// indented) and the owner's accounts. A transfer recorded through Transfers in transit loses its other side when it
// becomes a category (that side is voided). The server refuses lots and other owners' accounts.
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { get } from "../api";
import { localWrite } from "../local-write";
import { EditChoice, type ChoiceOption } from "../edit/EditChoice";

type Choices = {
  accounts: { id: string; name: string; entity_id: string }[];
  categories: { id: string; name: string; label: string; parent: string | null; type: string }[];
};

function categoryOptions(choices: Choices, type: string, group: string): ChoiceOption[] {
  const cats = choices.categories.filter((c) => c.type === type);
  const tops = new Set(cats.filter((c) => !c.parent).map((c) => c.label));
  const out: ChoiceOption[] = [];
  for (const c of cats) {
    if (!c.parent) {
      out.push({ id: c.id, label: c.label, full: c.label, group });
      // its sub-categories right after it, indented
      for (const k of cats.filter((k) => k.parent === c.label))
        out.push({ id: k.id, label: k.label, full: `${c.label}: ${k.label}`, group, child: true });
    } else if (!tops.has(c.parent)) out.push({ id: c.id, label: `${c.parent}: ${c.label}`, full: `${c.parent}: ${c.label}`, group });
  }
  return out;
}

/** The categories (sub-categories indented) and accounts an owner's transaction can be filed to, loaded once ``enabled`` */
export function useCounterOptions(ownerId: string, enabled: boolean, excludeAccountId?: string): ChoiceOption[] | undefined {
  const choices = useQuery({
    queryKey: ["questions", "choices", ownerId, true],
    queryFn: () => get<Choices>(`/questions/choices?entity_id=${encodeURIComponent(ownerId)}&kind=bank`),
    enabled: enabled && !!ownerId,
    staleTime: 60_000,
  }).data;
  return (
    choices && [
      ...categoryOptions(choices, "expense", "Spending"),
      ...categoryOptions(choices, "income", "Income"),
      ...choices.accounts
        .filter((a) => a.entity_id === ownerId && a.id !== excludeAccountId)
        .map((a) => ({ id: a.id, label: a.name, full: `Transfer: ${a.name}`, group: "Transfer with" })),
    ]
  );
}

export function ChangeCounter({ entryId, lineId, accountId, ownerId, text, amount }: {
  entryId: string;
  lineId: string;
  accountId: string;
  ownerId: string;
  text: string;
  amount?: string;
}) {
  const [open, setOpen] = useState(false);
  const options = useCounterOptions(ownerId, open, accountId);
  return (
    <EditChoice
      text={text || "Uncategorized"}
      amount={amount}
      label="Category or account"
      options={options}
      onOpen={() => setOpen(true)}
      onSave={(target) =>
        localWrite(`/api/v1/ledger/entries/${encodeURIComponent(entryId)}/counter`, { account_id: accountId, target_id: target, line_id: lineId }, "PUT")
      }
    />
  );
}
