"""Payees: which payee a source's wording means (aliases, processors, an institution's own charges, Plaid merchants,
ties), the registry's writes (create, aliases, rename, merge, assign) with their audit log, entries posted with a payee
and its wording, payee edits through the registry, and the migration of the purchases' merchants."""

import json
import sqlite3

import pytest

from finsoft.ledger import store
from finsoft.ledger.store import Editor, Entry, Ledger, LedgerError, Line, Payees
from finsoft.payees import Alias, Registry, clean, resolve, strip_processor, suggest_name

ALIASES = [
    Alias("hulu", "text", "hulu"), Alias("hulu", "text", "hlu"), Alias("hulu", "text", "huluplus", "Hulu Plus"),
    Alias("amazon", "text", "amazon"), Alias("amazon", "text", "prime video"),
    Alias("amazon", "text", "prime video channels", "Prime Video Channels"),
    Alias("aws", "text", "amazon web services"), Alias("netflix", "text", "netflix"), Alias("club", "text", "warehouse club"),
    Alias("spot", "merchant", "ent-spotify", "Premium"),
]
NAMES = {"hulu": "hulu", "amazon": "amazon", "first example bank": "bank"}


def r(description, **kw):
    return resolve(description, ALIASES, NAMES, **kw)


@pytest.mark.parametrize("description,payee,memo", [
    ("HLU*Hulu 123456789012-U", "hulu", None),                    # order numbers are not words
    ("Hlu Huluplus", "hulu", "Hulu Plus"),                        # the alias's memo says what was bought
    ("Huluplus", "hulu", "Hulu Plus"),
    ("Prime Video Channels - 1234", "amazon", "Prime Video Channels"),   # the longest alias wins
    ("Amazon Prime Video", "amazon", None),
    ("Amazon Web Services", "aws", None),                         # a business of its own keeps its own payee
    ("NFI*WWW.Netflix.COM/CC", "netflix", None),
    ("Netflix None        Springfield", "netflix", None),
])
def test_text_aliases(description, payee, memo):
    got = r(description)
    assert (got.how, got.payee_id, got.memo) == ("alias", payee, memo)


def test_a_plaid_merchant_alias_comes_first_and_an_alias_match_learns_the_merchant():
    got = r("SPOTIFY USA 800-555-0100", merchant_name="Spotify", merchant_entity_id="ent-spotify")
    assert (got.how, got.payee_id, got.memo) == ("merchant", "spot", "Premium")
    got = r("HLU*Hulu 1234-U", merchant_name="Hulu", merchant_entity_id="ent-hulu")
    assert (got.how, got.payee_id, got.alias) == ("alias", "hulu", ("merchant", "ent-hulu"))
    got = r("XYZ 1234", merchant_name="Hulu")                     # Plaid's merchant name matches an alias too
    assert (got.how, got.payee_id) == ("alias", "hulu")


@pytest.mark.parametrize("description,memo", [
    ("ANNUAL MEMBERSHIP FEE JANE DOE", "Annual membership fee"),  # the card holder's name is dropped
    ("Annual Membership Fee", "Annual membership fee"),
    ("ANNUAL MEMBERSHIP FEE JOHN DOE", "Annual membership fee"),
    ("First Example Bank Member Fee - 1234", "Membership fee"),   # the institution's own name in front
    ("Mem Rwds Annual Program Fee", "Annual program fee"),
    ("Annual Mmbrshp Fee", "Annual membership fee"),
    ("Annual Fee", "Annual fee"),
    ("Annual Fee Credit", "Annual fee credit"),
    ("INTEREST CHARGE ON PURCHASES", "Interest on purchases"),
    ("LATE FEE", "Late fee"),
])
def test_an_institutions_own_charge_is_paid_to_the_institution(description, memo):
    got = r(description, institution="First Example Bank")
    assert (got.how, got.payee_id, got.name, got.memo) == ("institution", "bank", "First Example Bank", memo)
    if not description.startswith("First Example Bank"):         # the payee is the account's institution, created if new
        other = r(description, institution="Second Bank")
        assert (other.how, other.payee_id, other.name) == ("institution", None, "Second Bank")
    else:                                                         # wording that names another bank is not this one's
        assert r(description, institution="Second Bank").how == "unresolved"


def test_fee_words_after_a_merchant_are_the_merchants():
    got = r("WAREHOUSE CLUB ANNUAL MEMBERSHIP FEE", institution="First Example Bank")
    assert (got.how, got.payee_id) == ("alias", "club")
    got = r("GYMCO ANNUAL MEMBERSHIP FEE", institution="First Example Bank")      # unknown merchant: asked, not the bank
    assert got.how == "unresolved" and got.name == "Gymco Annual Membership Fee"
    got = r("ANNUAL FEE", institution="First Example Bank", merchant_name="Gymco")  # Plaid names another merchant
    assert got.how == "unresolved"
    assert r("ANNUAL FEE").how == "unresolved"                    # no institution known


def test_processor_prefixes():
    assert strip_processor("SQ *BLUEDOOR Cafe") == ("BLUEDOOR Cafe", "Square")
    assert strip_processor("TST* Corner Grille") == ("Corner Grille", "Toast")
    assert strip_processor("Tst Maple Thai") == ("Maple Thai", "Toast")       # Toast and Square also without the star
    assert strip_processor("Sp * Sample Atelier") == ("Sample Atelier", "Shopify")
    assert strip_processor("PAYPAL *SAMPLE LIST 800 555 0100")[1] == "PayPal"
    assert strip_processor("PAYPAL INST XFER") == ("PAYPAL INST XFER", None)  # PayPal itself, not a prefix
    assert strip_processor("IN-N-OUT BURGER") == ("IN-N-OUT BURGER", None)    # a word, not Intuit's prefix
    assert strip_processor("SQ *") == ("SQ *", None)                          # nothing after it
    assert clean("PAYPAL *SAMPLESHOP      800 555 0100") == "sampleshop"
    got = r("SQ *BLUEDOOR Cafe")
    assert (got.how, got.name, got.alias, got.processor) == ("unresolved", "Bluedoor Cafe", ("text", "bluedoor cafe"), "Square")


def test_a_new_plaid_merchant_and_unresolved_wording():
    got = r("SPOTIFY P1A2B3", merchant_name="Spotify", merchant_entity_id="ent-new")
    assert (got.how, got.payee_id, got.name, got.alias) == ("plaid", None, "Spotify", ("merchant", "ent-new"))
    got = r("HULU", merchant_name="Hulu ", merchant_entity_id=None)          # an alias, not a new payee
    assert got.how == "alias"
    got = r("EXAMPLE GROCER #0012 A1B", merchant_name="Example Grocer")          # a name without an id is only suggested
    assert (got.how, got.name, got.alias) == ("unresolved", "Example Grocer", ("text", "example grocer"))
    assert suggest_name("SPRINGFIELD GARDEN SUPPLY SPRINGFIELD IL") == "Springfield Garden Supply Springfield"   # trailing state dropped
    assert suggest_name("ACME WIDGETS LLC") == "Acme Widgets LLC"
    got = r("#12345 6789")
    assert (got.how, got.name, got.alias) == ("unresolved", None, None)


def test_two_payees_tied_is_no_guess():
    aliases = [Alias("a", "text", "blue river"), Alias("b", "text", "river cafe")]
    got = resolve("BLUE RIVER CAFE", aliases, {})
    assert got.how == "unresolved" and got.payee_id is None
    aliases.append(Alias("a", "text", "blue river cafe"))
    assert resolve("BLUE RIVER CAFE", aliases, {}).payee_id == "a"


# ---- the registry -------------------------------------------------------------------------------------------------

@pytest.fixture
def ledger(tmp_path):
    db = store.create(tmp_path / "ledger.sqlite")
    now = store.now()
    db.execute("INSERT INTO entities (id, name, kind, created_at) VALUES ('home', 'Household', 'individual', ?)", (now,))
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) VALUES (?,?,?,?,?,?,?,?)", [
        ("chk", "home", "asset", "bank", "Checking", 1, "manual", now),
        ("fun", "home", "expense", "category", "Entertainment", 0, "manual", now)])
    db.execute("INSERT INTO assets (id, kind, symbol) VALUES ('USD', 'currency', 'USD')")
    db.execute("INSERT INTO periods VALUES ('home', '2025-12-31', 'filed')")
    db.commit()
    return Ledger(db, actor="test")


def pay(ledger, day="2026-03-01", amount="15.99", **kw):
    entry_id = ledger.post(Entry(day, "payment", "manual", [Line("chk", f"-{amount}", asset_id="USD", quantity=f"-{amount}"),
                                                             Line("fun", amount)], **kw), allow_closed=True)
    ledger.db.commit()
    return entry_id


def row(ledger, sql, *args):
    return dict(ledger.db.execute(sql, args).fetchone())


def actions(ledger):
    return [r[0] for r in ledger.db.execute("SELECT action FROM audit_log WHERE action LIKE 'payee%' ORDER BY id")]


def test_create_find_and_aliases(ledger):
    p = Payees(ledger.db, "test")
    hulu = p.ensure("  Hulu ", "manual")
    assert p.ensure("HULU", "manual") == hulu and p.find("hulu") == hulu and p.find("Netflix") is None
    a = p.add_alias(hulu, "text", "HLU*Hulu", "manual")
    assert row(ledger, "SELECT pattern, memo FROM payee_aliases WHERE id = ?", a) == {"pattern": "hlu hulu", "memo": None}
    assert p.add_alias(hulu, "text", "hlu hulu", "manual", memo="Hulu Plus") == a          # same alias: memo updated
    assert row(ledger, "SELECT memo FROM payee_aliases WHERE id = ?", a)["memo"] == "Hulu Plus"
    netflix = p.ensure("Netflix", "manual")
    with pytest.raises(LedgerError, match="already means Hulu"):
        p.add_alias(netflix, "text", "HLU HULU", "manual")
    with pytest.raises(LedgerError):
        p.add_alias(netflix, "text", "NF 123", "manual")                                     # too short once digits go
    with pytest.raises(LedgerError):
        p.ensure(" ", "manual")
    p.add_alias(netflix, "merchant", "ent-nf", "feed:plaid")
    p.remove_alias(a)
    ledger.db.commit()
    reg = Registry(ledger.db)
    assert reg.resolve("NETFLIX.COM", merchant_entity_id="ent-nf").payee_id == netflix
    assert reg.patterns(hulu) == [] and reg.display[netflix] == "Netflix"
    assert actions(ledger) == ["payee_create", "payee_alias_add", "payee_alias_memo", "payee_create", "payee_alias_add",
                               "payee_alias_remove"]


def test_post_with_a_payee_keeps_its_name_and_the_wording(ledger):
    p = Payees(ledger.db, "test")
    hulu = p.ensure("Hulu", "manual")
    e = pay(ledger, payee="whatever", payee_id=hulu, memo="Hulu Plus", description="HLU*Hulu 1234-U")
    assert row(ledger, "SELECT payee, payee_id, memo, description FROM entries WHERE id = ?", e) == {
        "payee": "Hulu", "payee_id": hulu, "memo": "Hulu Plus", "description": "HLU*Hulu 1234-U"}
    with pytest.raises(LedgerError, match="unknown payee"):
        pay(ledger, payee_id="pay_nope")


def test_rename_merge_and_assign(ledger):
    p = Payees(ledger.db, "test")
    hulu, plus = p.ensure("Hulu", "manual"), p.ensure("Huluplus", "manual")
    p.add_alias(plus, "text", "huluplus", "manual", memo="Hulu Plus")
    old = pay(ledger, "2025-06-01", payee="Hlu Huluplus")                      # a filed year: a payee changes no figure
    p.assign(old, plus, memo="Hulu Plus", description="Hlu Huluplus")
    owned = pay(ledger, payee="x", memo="the owner's memo")
    p.assign(owned, plus, memo="Hulu Plus", description="HULUPLUS")
    assert row(ledger, "SELECT payee, memo, description FROM entries WHERE id = ?", owned) == {
        "payee": "Huluplus", "memo": "the owner's memo", "description": "HULUPLUS"}           # an owner's memo stays
    assert p.assign(owned, plus, description="changed") == {}                                # the wording is never replaced
    p.rename(hulu, "Hulu LLC")
    with pytest.raises(LedgerError, match="merge them"):
        p.rename(plus, "hulu llc")
    p.merge(plus, hulu)
    ledger.db.commit()
    assert {r[0] for r in ledger.db.execute("SELECT payee FROM entries")} == {"Hulu LLC"}
    assert {r[0] for r in ledger.db.execute("SELECT payee_id FROM entries")} == {hulu}
    assert row(ledger, "SELECT payee_id FROM payee_aliases WHERE pattern = 'huluplus'")["payee_id"] == hulu
    assert p.find("Huluplus") == hulu                                                         # a merged name leads to its payee
    with pytest.raises(LedgerError, match="merged"):
        p.assign(old, plus)
    with pytest.raises(LedgerError):
        p.merge(hulu, hulu)
    merge = json.loads(row(ledger, "SELECT detail FROM audit_log WHERE action = 'payee_merge'")["detail"])
    assert merge == {"from": "Huluplus", "into": hulu, "name": "Hulu LLC", "aliases": 1, "entries": 2, "purchases": 0}
    assert Registry(ledger.db).names == {"hulu llc": hulu}


def test_editing_a_payee_uses_the_registry(ledger, tmp_path):
    e = pay(ledger, payee="STORE 12345")
    hulu = Payees(ledger.db, "test").ensure("Hulu", "manual")
    ledger.db.commit()
    editor = Editor(tmp_path / "ledger.sqlite", "owner")
    assert editor.set_text(e, payee=" hulu ") == {"id": e, "payee": "Hulu"}                  # the known payee, its spelling
    assert row(ledger, "SELECT payee, payee_id FROM entries WHERE id = ?", e) == {"payee": "Hulu", "payee_id": hulu}
    editor.set_text(e, payee="Corner Store")                                                  # a new name is a new payee
    new = Payees(ledger.db).find("corner store")
    assert new and row(ledger, "SELECT payee, payee_id FROM entries WHERE id = ?", e) == {"payee": "Corner Store", "payee_id": new}
    editor.set_text(e, payee="")
    assert row(ledger, "SELECT payee, payee_id FROM entries WHERE id = ?", e) == {"payee": None, "payee_id": None}


def test_the_migration_turns_merchants_into_payees(tmp_path):
    db = sqlite3.connect(tmp_path / "old.sqlite")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    paths = sorted(store.MIGRATIONS.glob("*.sql"))
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
    for path in paths:
        if path.name.startswith("0025"):
            break
        db.executescript(path.read_text())
        db.execute("INSERT INTO schema_migrations VALUES (?,?,?)", (int(path.name[:4]), path.name, store.now()))
    db.execute("INSERT INTO merchants VALUES ('mer_1', 'Shopmart', ?, '2026-01-01')", (json.dumps(["shopmart", "smart pay", ""]),))
    db.execute("INSERT INTO purchases (id, merchant_id, order_ref, ordered_on, subtotal, total, books, fingerprint, origin, created_at, "
               "updated_at) VALUES ('pu_1', 'mer_1', 'A-1', '2026-01-02', '5', '5', '[]', 'f', 'mcp:x', 'now', 'now')")
    db.commit()
    assert store.migrate(db) == 27
    assert [tuple(x) for x in db.execute("SELECT payee_id, kind, pattern, origin FROM payee_aliases ORDER BY pattern")] == [
        ("mer_1", "text", "shopmart", "purchases"), ("mer_1", "text", "smart pay", "purchases")]
    assert [x[1] for x in db.execute("PRAGMA table_info(payees)")] == ["id", "name", "created_at", "merged_into"]
    assert db.execute("SELECT m.name FROM purchases pu JOIN payees m ON m.id = pu.merchant_id").fetchone()[0] == "Shopmart"
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_payees_own_name_finds_it():
    got = r("EXAMPLE GROCER #0012", merchant_name="Hulu")                       # Plaid's merchant name is a payee's name
    assert (got.how, got.payee_id) == ("alias", "hulu")                        # (here an alias too)
    names = {"example grocer": "eg"}
    assert resolve("EXAMPLE GROCER #0012", [], names).payee_id == "eg"           # the whole cleaned wording is the name
    got = resolve("STORE 12", [], names, merchant_name="Example Grocer", merchant_entity_id="ent-eg")
    assert (got.how, got.payee_id, got.alias) == ("name", "eg", ("merchant", "ent-eg"))
    assert resolve("EXAMPLE GROCER FUEL #12", [], names).how == "unresolved"     # a name inside other words is not enough


def test_a_name_with_digits_is_not_matched_by_what_is_left_of_it():
    names = {"mail4less.com": "fax", "7-eleven": "seven", "corner shop": "c1", "corner-shop": "c2"}
    assert resolve("Shop2000.Com", [], names).how == "unresolved"             # "com" is not Mail4Less.com
    assert resolve("123XY.COM", [], names).how == "unresolved"
    assert resolve("MAIL4LESS.COM", [], names).payee_id == "fax"                # the name itself still finds it
    assert resolve("7-ELEVEN", [], names).payee_id == "seven"
    assert resolve("ELEVEN 4411", [], names).how == "unresolved"
    assert resolve("CORNER SHOP 12", [], names).how == "unresolved"            # two payees share the cleaned name: a tie


def test_interest_paid_to_the_owner_is_the_institutions():
    got = resolve("Interest Paid", [], {}, institution="Example Savings Bank")
    assert (got.how, got.name, got.memo) == ("institution", "Example Savings Bank", "Interest paid")
    got = resolve("Example Money Interest Payment", [], {}, institution="Example Money")
    assert (got.how, got.name, got.memo) == ("institution", "Example Money", "Interest paid")


def test_bare_account_movements_have_no_payee():
    from finsoft.payees import no_payee
    assert no_payee("ATM WITHDRAWAL AUTHORIZED ON 11/07 100 Main St Springfield IL 0001234 ATM ID 0123X CARD 4242")
    assert no_payee("MOBILE DEPOSIT : REF NUMBER :123456789012") and no_payee("ONLINE TRANSFER FROM SMITH J REF #IB0")
    assert not no_payee("Bank of America") and not no_payee("Deposito Cafe") and not no_payee("Checkers Drive-In")
