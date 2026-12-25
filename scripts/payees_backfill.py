"""History clean-up of payees (docs/payees.md, "History"): entries posted before payees existed keep their source's
text as payee. This names them in batches the owner approves, largest first; amounts never change.

    python scripts/payees_backfill.py propose [--data DIR]
        Read-only. Groups every payee text of entries without a payee by its cleaned words (processor prefixes, store
        numbers and other words with digits removed); wording the registry already knows goes to its payee. Writes
        <data>/payees-backfill/groups.csv (largest first: key, entries, per owner, the texts, a suggested name).

    python scripts/payees_backfill.py suggest [--data DIR] [--limit N]
        A first pass by the AI suggestions service (docs/payees.md, "AI suggestions"; the OpenAI key from the secret
        store, the model, prices and monthly cap from the ledger's settings): each group not yet decided in a batch file
        — up to four of its texts, how many entries, personal or company book, never amounts or owner names — with the
        registry's payee names to reuse. Writes <data>/payees-backfill/ai-first-pass.csv (action, payee, confidence, why
        unsure) for review; changes nothing in the books but the AI usage log. Stops at the monthly cap.

    python scripts/payees_backfill.py apply BATCH.csv [--data DIR] [--dry-run]
        BATCH.csv: one row per group: key, action, payee, memo (and anything else, ignored). Actions:
          payee  — the entries get the payee (found by name, else created); their text is kept as the description;
                   ``memo`` (optional): what the text said besides the payee (a project), set where the memo is empty;
          memo   — the text is not a payee but what the entry is: it moves to the memo (when the memo is empty) and is
                   kept as the description; the entry has no payee;
          skip   — left as it is.
        Only entries without a payee are changed. One audit log row per group (``payee_backfill``) lists its entries,
        so a group can be undone: each entry's description holds its old text.
"""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))

from finsoft.ledger import store                                     # noqa: E402
from finsoft.payees import Registry, clean, suggest_name             # noqa: E402

DEFAULT_DATA = REPO.parent / "local-data"


def key_of(registry, text):
    res = registry.resolve(text)
    if res.how in ("alias", "name", "merchant") and res.payee_id:
        return "=" + registry.display[res.payee_id], registry.display[res.payee_id]
    k = clean(text) or " ".join(text.lower().split())
    return k, suggest_name(text) or text.strip()


def groups(db):
    registry = Registry(db)
    entities = dict(db.execute("SELECT id, name FROM entities"))
    found = {}
    rows = db.execute("""SELECT e.id, e.payee, (SELECT a.entity_id FROM lines l JOIN accounts a ON a.id = l.account_id
                                                 WHERE l.entry_id = e.id LIMIT 1) AS entity
                         FROM entries e WHERE e.status = 'posted' AND e.payee IS NOT NULL AND e.payee_id IS NULL""")
    for r in rows:
        key, name = key_of(registry, r["payee"])
        g = found.setdefault(key, {"key": key, "entries": 0, "owners": Counter(), "texts": Counter(), "suggested": name})
        g["entries"] += 1
        g["owners"][entities.get(r["entity"], r["entity"])] += 1
        g["texts"][r["payee"]] += 1
    return sorted(found.values(), key=lambda g: (-g["entries"], g["key"]))


def propose(data):
    db = store.connect(data / "finsoft.sqlite", readonly=True)
    try:
        out = groups(db)
    finally:
        db.close()
    folder = data / "payees-backfill"
    folder.mkdir(exist_ok=True)
    path = folder / "groups.csv"
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank", "key", "entries", "owners", "texts", "distinct_texts", "suggested"])
        for n, g in enumerate(out, 1):
            texts = "; ".join(t for t, _ in g["texts"].most_common(6))
            w.writerow([n, g["key"], g["entries"], "; ".join(f"{o} {c}" for o, c in g["owners"].most_common()), texts,
                        len(g["texts"]), g["suggested"]])
    total = sum(g["entries"] for g in out)
    print(f"{len(out)} groups, {total} entries -> {path}")
    for n in (50, 100, 200, 500, 1000):
        print(f"  top {n}: {100 * sum(g['entries'] for g in out[:n]) / max(total, 1):.1f}% of entries")


FIRST_PASS = """You help clean up the payee names of a household's and its small companies' past bookkeeping entries.
Each group is one payee text as an old finance program stored it (several spellings of it), with how many entries use
it and whether the book is personal or a company's. For each group decide:

- "payee": the text names who was paid or who paid. Give the payee's name: the company that bills the charge, named as
  people know it, in proper case ("Example Grocer", "The Corner Hardware Store", "Joe's"). Use the exact spelling of a name from the
  known payees when it is the same company. A brand billed by its parent goes under the parent (YouTube Premium:
  Google). Card processors in front ("SQ *", "TST*", "SP *", "PAYPAL *", "IN *") are not the payee; store numbers,
  cities, states, phone numbers and order references are not part of the name. A person's name stays a person's name
  ("Jane Doe"). A card or bank named in the text ("First Example Bank Payment") is that bank ("First Example Bank").
- "memo": the text is not a payee but says what the entry is — a category word ("Groceries", "Dining", "Gas"), a
  transfer between the owner's own accounts, a deposit, cash or ATM withdrawal, a fee or interest without the bank's
  name, an adjustment, a refund note. Words may be in any language.
- "skip": you cannot tell what it is at all.

Confidence 0 to 1. When below 0.7, say in a few words what is unclear (unsure_reason); otherwise null."""

FIRST_PASS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["id", "action", "payee", "confidence", "unsure_reason"],
        "properties": {"id": {"type": "string"}, "action": {"type": "string", "enum": ["payee", "memo", "skip"]},
                       "payee": {"type": ["string", "null"]}, "confidence": {"type": "number"},
                       "unsure_reason": {"type": ["string", "null"]}}}}},
}


def decided(folder):
    """Keys a batch file already decided (whatever the action), so a first pass leaves them out."""
    out = set()
    for path in sorted(folder.glob("batch-*.csv")):
        if path.name.endswith(".proposed.csv"):
            continue
        with path.open(newline="") as f:
            out |= {row["key"] for row in csv.DictReader(f)}
    return out


def suggest(data, limit=None, size=60, workers=6, transport=None, secrets=None):
    import concurrent.futures
    from decimal import Decimal
    from finsoft import config as configuration
    from finsoft.security.secrets import open_secrets
    from finsoft.suggest import service as ai
    from finsoft.suggest.openai_client import OpenAI, OpenAIError

    folder = data / "payees-backfill"
    path = data / "finsoft.sqlite"
    secrets = secrets or open_secrets(configuration.load({"FINSOFT_DATA_DIR": str(data)})).app
    key = secrets.get(ai.SERVICE, ai.KEY)
    if not key:
        raise SystemExit("No OpenAI key: enter it on the Match rules page first")
    svc = ai.SuggestionService(path, secrets, transport)
    db = store.connect(path)
    try:
        settings = ai._setting(db)
        kinds = {r["name"]: ("company" if r["kind"] in store.COMPANY_KINDS else "personal") for r in db.execute("SELECT name, kind FROM entities")}
        names = sorted(r[0] for r in db.execute("SELECT name FROM payees WHERE merged_into IS NULL"))
        done = decided(folder)
        with (folder / "groups.csv").open(newline="") as f:
            todo = [g for g in csv.DictReader(f) if g["key"] not in done and not g["key"].startswith("=")]
        if limit:
            todo = todo[:limit]
        books = lambda owners: sorted({kinds.get(o.rsplit(" ", 1)[0], "personal") for o in owners.split("; ") if o})
        batches = [todo[i:i + size] for i in range(0, len(todo), size)]
        client = OpenAI(key, transport)

        def ask(batch):
            groups = [{"id": f"g{n}", "texts": g["texts"].split("; ")[:4], "entries": int(g["entries"]), "books": books(g["owners"])}
                      for n, g in enumerate(batch)]
            return client.respond(settings["model"], FIRST_PASS, json.dumps({"known_payees": names, "groups": groups}),
                                  FIRST_PASS_SCHEMA, "payee_first_pass")

        results, spent = {}, svc._spent(db)
        cap = Decimal(settings["monthly_cap_usd"])
        price_in, price_out = Decimal(settings["price_input_per_mtok"]), Decimal(settings["price_output_per_mtok"])
        with concurrent.futures.ThreadPoolExecutor(workers) as pool:
            for start in range(0, len(batches), workers):
                if spent >= cap:
                    print(f"Stopped at the monthly cap (${cap}); {len(batches) - start} batches not sent")
                    break
                wave = batches[start:start + workers]
                for batch, future in [(b, pool.submit(ask, b)) for b in wave]:
                    try:
                        answer, usage = future.result()
                    except OpenAIError as error:
                        svc._usage(db, settings["model"], len(batch), {}, Decimal(0), f"error: {error.code}"[:80])
                        db.commit()
                        print("error:", error.code, error.message[:120])
                        continue
                    cost = (Decimal(usage["input_tokens"]) * price_in + Decimal(usage["output_tokens"]) * price_out) / Decimal(1_000_000)
                    spent += cost
                    svc._usage(db, settings["model"], len(batch), usage, cost, "ok")
                    db.commit()
                    by_id = {a.get("id"): a for a in answer.get("items") or [] if isinstance(a, dict)}
                    for n, g in enumerate(batch):
                        results[g["key"]] = (g, by_id.get(f"g{n}") or {})
                print(f"{min(start + workers, len(batches))}/{len(batches)} batches, ${spent:.4f} this month")
    finally:
        db.close()
    out = folder / "ai-first-pass.csv"
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "entries", "action", "payee", "confidence", "unsure_reason", "owners", "texts"])
        for g in todo:
            if g["key"] not in results:
                continue
            _, a = results[g["key"]]
            action = a.get("action") if a.get("action") in ("payee", "memo", "skip") else "skip"
            payee = " ".join(str(a.get("payee") or "").split())[:120] if action == "payee" else ""
            if action == "payee" and not payee:
                action = "skip"
            w.writerow([g["key"], g["entries"], action, payee, a.get("confidence"), a.get("unsure_reason") or "", g["owners"], g["texts"]])
    print(f"{len(results)} groups -> {out}")
    return out


def apply(data, batch, dry_run=False, actor="backfill"):
    plan = {}
    with open(batch, newline="") as f:
        for row in csv.DictReader(f):
            action = (row.get("action") or "").strip().lower()
            if action not in ("payee", "memo", "skip"):
                raise SystemExit(f"{row.get('key')!r}: action must be payee, memo or skip (not {action!r})")
            if action == "payee" and not (row.get("payee") or "").strip():
                raise SystemExit(f"{row.get('key')!r}: a payee name is needed")
            plan[row["key"]] = (action, " ".join((row.get("payee") or "").split()), " ".join((row.get("memo") or "").split()))
    path = data / "finsoft.sqlite"
    db = store.connect(path, readonly=dry_run)
    counts = Counter()
    try:
        registry = Registry(db)
        members = defaultdict(list)
        for r in db.execute("SELECT id, payee FROM entries WHERE status = 'posted' AND payee IS NOT NULL AND payee_id IS NULL"):
            key, _ = key_of(registry, r["payee"])
            if key in plan:
                members[key].append(r["id"])
        missing = [k for k in plan if k not in members]
        if missing:
            print(f"{len(missing)} keys match no entry now (already named, or the key changed): {missing[:5]}")
        if dry_run:
            for key, ids in members.items():
                counts[plan[key][0]] += len(ids)
            print("dry run:", dict(counts), "payees to create:",
                  sorted({p for a, p, _m in (plan[k] for k in members) if a == "payee" and not store.Payees(db).find(p)}))
            return dict(counts)
        with db:
            payees, ledger = store.Payees(db, actor), store.Ledger(db, actor)
            for key, ids in members.items():
                action, name, memo = plan[key]
                if action == "skip":
                    counts["skip"] += len(ids)
                    continue
                payee_id = payees.ensure(name, actor) if action == "payee" else None
                changed = payees.backfill(ids, payee_id, memo if action == "payee" else None)
                ledger.log("payee_backfill", payee_id or key, {"key": key, "action": action, "payee": name or None,
                                                              "memo": memo or None, "entries": changed})
                counts[action] += len(changed)
        print(dict(counts))
        return dict(counts)
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("propose", "suggest", "apply"))
    parser.add_argument("batch", nargs="?")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.command == "propose":
        propose(args.data)
    elif args.command == "suggest":
        suggest(args.data, args.limit)
    else:
        if not args.batch:
            raise SystemExit("apply needs the batch file")
        apply(args.data, args.batch, args.dry_run)


if __name__ == "__main__":
    main()
