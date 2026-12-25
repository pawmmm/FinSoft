"""Which payee a source's wording means (docs/payees.md). Pure: no database, no writes.

``resolve`` tries, in order:

1. a ``merchant`` alias for Plaid's ``merchant_entity_id``;
2. ``text`` aliases contained in the cleaned wording (or Plaid's merchant name): the longest wins, a tie between two
   payees is no match;
3. an institution's own charge (annual fee, interest, late fee…): the account's institution is the payee;
4. Plaid's merchant name, or the whole cleaned wording, is a payee's name;
5. Plaid's merchant (an entity id with a name) not yet known: that name, with a ``merchant`` alias to add;
6. otherwise unresolved, with a suggested name and alias for the question that asks.
"""

import re
from dataclasses import dataclass

# Card processors that put their name in front of the merchant's ("SQ *BLUEDOOR CAFE"): the merchant is what follows.
# A star after the prefix is required, except for the few that bank exports often show without one ("Tst Maple Thai").
PROCESSORS = {
    "sq": "Square", "squ": "Square", "tst": "Toast", "sp": "Shopify", "paypal": "PayPal", "pp": "PayPal", "ady": "Adyen",
    "cko": "Checkout.com", "fs": "FastSpring", "wpy": "WePay", "in": "Intuit", "py": "Payeezy", "bt": "Braintree",
    "clv": "Clover", "sumup": "SumUp", "iz": "Zettle", "zettle": "Zettle",
}
STARLESS = {"sq", "tst"}
_PREFIX = re.compile(r"^\s*(" + "|".join(sorted(PROCESSORS, key=len, reverse=True)) + r")\s*\*\s*", re.I)
_STARLESS = re.compile(r"^\s*(" + "|".join(STARLESS) + r")\s+(?=\S)", re.I)

STATES = set("""al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or
pa ri sc sd tn tx ut vt va wa wv wi wy dc""".split())

# An institution's own charges, as normalised words at the start of the wording (after the institution's name and the
# qualifiers below), with the memo they file under. What follows them (a card holder's name) is dropped.
FEES = [(tuple(words.split()), label) for words, label in (
    ("annual membership fee", "Annual membership fee"), ("annual mmbrshp fee", "Annual membership fee"),
    ("renewal membership fee", "Membership fee renewal"), ("adjust membership fee", "Membership fee adjustment"),
    ("membership fee", "Membership fee"), ("member fee", "Membership fee"), ("annual program fee", "Annual program fee"),
    ("annual fee credit", "Annual fee credit"), ("annual fee", "Annual fee"), ("late fee", "Late fee"),
    ("late payment fee", "Late fee"), ("returned payment fee", "Returned payment fee"),
    ("foreign transaction fee", "Foreign transaction fee"), ("intl transaction fee", "Foreign transaction fee"),
    ("international transaction fee", "Foreign transaction fee"), ("overdraft fee", "Overdraft fee"),
    ("nsf fee", "Insufficient funds fee"), ("monthly maintenance fee", "Monthly maintenance fee"),
    ("monthly service fee", "Monthly service fee"), ("service charge", "Service charge"), ("wire fee", "Wire fee"),
    ("cash advance fee", "Cash advance fee"), ("balance transfer fee", "Balance transfer fee"),
    ("interest charge on purchases", "Interest on purchases"), ("interest charge on cash advances", "Interest on cash advances"),
    ("purchase interest charge", "Interest on purchases"), ("cash advance interest charge", "Interest on cash advances"),
    ("interest charge", "Interest charge"), ("finance charge", "Finance charge"),
    ("interest paid", "Interest paid"), ("interest payment", "Interest paid"), ("interest earned", "Interest earned"),
    ("interest credit", "Interest paid"),
    ("safe box annual fee", "Safe deposit box fee"), ("safe deposit box fee", "Safe deposit box fee"),
)]
FEES.sort(key=lambda f: len(f[0]), reverse=True)
QUALIFIERS = {"mem", "rwds", "rewards", "membership", "card", "credit", "acct", "account"}


NO_PAYEE = [tuple(p.split()) for p in (
    "atm withdrawal", "atm cash", "atm deposit", "mobile deposit", "edeposit", "deposit", "check", "online transfer",
    "recurring transfer", "wire transfer", "transfer to", "transfer from")]


def no_payee(text):
    """True when the wording is only the bank's account movement (an ATM withdrawal, a deposited check, a transfer):
    there is no company to name, whatever follows (an address, a reference)."""
    words = tuple(norm(text).split())
    return any(words[:len(p)] == p for p in NO_PAYEE)


def norm(text):
    """Normalised words: lower case, letters and digits only, without words that carry digits (store numbers, order
    references, phone numbers, card ends). The same as the bank feed's payee key."""
    words = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()
    return " ".join(w for w in words if not any(c.isdigit() for c in w))


def name_norms(names):
    """{normalised name: payee id} for matching wording to a payee's name. A name with a word that carries digits is left
    out (normalising would drop that word: "Mail4Less.com" would become "com" and match any ".com"), and so is a
    normalised name two payees share (a tie is no match)."""
    out, shared = {}, set()
    for name, payee_id in names.items():
        key = norm(name)
        if not key or key != " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split()):
            continue
        if key in out and out[key] != payee_id:
            shared.add(key)
        out[key] = payee_id
    return {k: v for k, v in out.items() if k not in shared}


def strip_processor(text):
    """(the wording without a card processor's prefix, the processor's name or None)."""
    text = text or ""
    m = _PREFIX.match(text)
    if m and text[m.end():].strip():
        return text[m.end():], PROCESSORS[m.group(1).lower()]
    m = _STARLESS.match(text)
    if m and norm(text[m.end():]):
        return text[m.end():], PROCESSORS[m.group(1).lower()]
    return text, None


def clean(text):
    """The wording's normalised words without a processor's prefix."""
    return norm(strip_processor(text)[0])


def suggest_name(text):
    """A payee name for wording nobody named yet: its cleaned words in title case, without a trailing state."""
    words = clean(text).split()
    if len(words) > 2 and words[-1] in STATES:
        words = words[:-1]
    return " ".join(_title(w) for w in words)


def _title(word):
    return word.upper() if word in ("llc", "inc", "usa", "us", "aws", "atm") else word.capitalize()


@dataclass(frozen=True)
class Alias:
    payee_id: str
    kind: str          # 'merchant' or 'text'
    pattern: str
    memo: str | None = None


@dataclass(frozen=True)
class Resolution:
    how: str                          # 'merchant', 'alias', 'institution', 'name', 'plaid', 'unresolved'
    payee_id: str | None = None       # the payee (None: one to create by ``name``); unresolved: the suggested one, if known
    name: str | None = None           # the payee's name (to create, or suggested when unresolved)
    memo: str | None = None
    alias: tuple | None = None        # (kind, pattern) to add for this wording, when it is not yet an alias
    processor: str | None = None      # the card processor named in front of the merchant


def _contains(text, pattern):
    return bool(pattern) and f" {pattern} " in f" {text} "


def _fee(text, institution):
    """(label) when the wording is the institution's own charge."""
    words = text.split()
    inst = norm(institution).split()
    if inst and words[:len(inst)] == inst:
        words = words[len(inst):]
    for _ in range(3):
        if words and words[0] in QUALIFIERS and not any(tuple(words[:len(f)]) == f for f, _l in FEES):
            words = words[1:]
    for phrase, label in FEES:
        if tuple(words[:len(phrase)]) == phrase:
            return label
    return None


def resolve(description, aliases, names, merchant_name=None, merchant_entity_id=None, institution=None, norms=None):
    """The payee of a source's wording. ``aliases``: the registry's :class:`Alias` list; ``names``: {lower-case payee
    name: payee id} of the payees not merged away; ``norms``: the same by normalised name (worked out when not given);
    ``institution``: the name of the account's institution."""
    wording, processor = strip_processor(description)
    text = norm(wording)
    merchant = clean(merchant_name)

    if merchant_entity_id:
        for a in aliases:
            if a.kind == "merchant" and a.pattern == merchant_entity_id:
                return Resolution("merchant", a.payee_id, memo=a.memo, processor=processor)

    best, size, payees = None, (0, 0), set()
    for a in aliases:
        if a.kind != "text" or not (_contains(text, a.pattern) or _contains(merchant, a.pattern)):
            continue
        key = (len(a.pattern.split()), len(a.pattern))
        if key > size:
            best, size, payees = a, key, {a.payee_id}
        elif key == size:
            payees.add(a.payee_id)
    if best is not None and len(payees) == 1:
        alias = ("merchant", merchant_entity_id) if merchant_entity_id else None
        return Resolution("alias", best.payee_id, memo=best.memo, alias=alias, processor=processor)

    if institution and text and (not merchant or _contains(norm(institution), merchant) or _contains(merchant, norm(institution))):
        label = _fee(text, institution)
        if label:
            name = " ".join(institution.split())
            return Resolution("institution", names.get(name.lower()), name=name, memo=label)

    exact = " ".join((wording or "").lower().split())
    if exact in names:                                   # the wording is a payee's name as it is ("Mail4Less.com")
        alias = ("merchant", merchant_entity_id) if merchant_entity_id else None
        return Resolution("name", names[exact], alias=alias, processor=processor)
    norms = name_norms(names) if norms is None else norms
    for candidate in (merchant, text):
        if candidate and candidate in norms:
            alias = ("merchant", merchant_entity_id) if merchant_entity_id else None
            return Resolution("name", norms[candidate], alias=alias, processor=processor)

    if merchant_entity_id and merchant_name and merchant_name.strip():
        name = " ".join(merchant_name.split())
        return Resolution("plaid", names.get(name.lower()), name=name, alias=("merchant", merchant_entity_id), processor=processor)

    if best is not None:                       # two payees tie: asked, with neither guessed
        return Resolution("unresolved", name=suggest_name(description), alias=("text", text) if text else None, processor=processor)
    suggestion = " ".join(merchant_name.split()) if merchant_name and merchant_name.strip() else suggest_name(description)
    return Resolution("unresolved", names.get(suggestion.lower()) if suggestion else None, name=suggestion or None,
                      alias=("text", text) if text else None, processor=processor)
