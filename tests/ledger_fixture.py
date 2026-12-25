"""A small synthetic ledger of record: a household (with a retirement plan) and a company, posted
through the ledger's own posting rules."""

from finsoft.ledger import store
from finsoft.ledger.store import Entry, Ledger, Line

AS_OF = "2026-03-31"


def make_ledger(path):
    db = store.create(path)
    now = store.now()
    db.executemany("INSERT INTO entities (id, name, kind, taxable, created_at) VALUES (?,?,?,?,?)", [
        ("personal", "Me", "individual", 1, now), ("retirement", "My 401(k)", "retirement_plan", 0, now),
        ("acme", "Acme", "company", 1, now), ("nobody", "Nobody", "company", 1, now)])
    db.executemany("INSERT INTO books VALUES (?,?,?,?)", [
        ("personal", "Personal", "personal", 0), ("acme", "Acme", "company", 1), ("empty", "No accounts", "company", 2)])
    db.executemany("INSERT INTO book_entities VALUES (?,?)", [
        ("personal", "personal"), ("personal", "retirement"), ("acme", "acme"), ("empty", "nobody")])
    accounts = [
        # id, entity, type, subtype, name, custody, closed_on, placement, asset_class
        ("chk", "personal", "asset", "bank", "Checking", None, None, None, None),
        ("visa", "personal", "liability", "credit_card", "Visa", None, None, None, None),
        ("brk", "personal", "asset", "investment", "Brokerage", None, None, None, None),
        ("house", "personal", "asset", "property", "House", None, None, None, None),
        ("mortgage", "personal", "liability", "loan", "Mortgage", None, None, None, None),
        ("famloan", "personal", "liability", "loan", "Family loan", None, None, None, None),
        ("ira", "personal", "asset", "investment", "Brokerage IRA", None, None, None, None),
        ("old", "personal", "asset", "bank", "Old savings", None, "2024-01-01", None, None),
        ("trust", "retirement", "asset", "investment", "Trust brokerage", None, None, None, None),
        ("art", "personal", "asset", "investment", "Art Fund", None, None, "investments/unconventional", "art"),
        ("w1", "personal", "asset", "crypto_wallet", "Ledger", "self", None, None, None),
        ("w2", "personal", "asset", "crypto_wallet", "Phantom", "self", None, None, None),
        ("ex", "personal", "asset", "crypto_exchange", "Kraken", "broker", None, None, None),
        ("dw", "acme", "asset", "crypto_wallet", "Acme wallet", "self", None, None, None),
    ]
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, custody, closed_on, placement, "
                   "asset_class, origin, created_at) VALUES (?,?,?,?,?,1,?,?,?,?,'manual',?)", [a + (now,) for a in accounts])
    db.execute("UPDATE accounts SET secured_by = 'house' WHERE id = 'mortgage'")
    db.execute("UPDATE accounts SET retirement = 1 WHERE id IN ('ira', 'trust')")
    others = [
        ("open_p", "personal", "equity", "opening_balance", "Opening balance", None),
        ("open_r", "retirement", "equity", "opening_balance", "Opening balance", None),
        ("open_a", "acme", "equity", "opening_balance", "Opening balance", None),
        ("transit", "personal", "asset", "in_transit", "Transfers in transit", None),
        ("salary", "personal", "income", "category", "Salary", None),
        ("divs", "personal", "income", "category", "Dividend income", None),
        ("groceries", "personal", "expense", "category", "Groceries", None),
        ("auto", "personal", "expense", "category", "Auto", None),
        ("fuel", "personal", "expense", "category", "Fuel", "auto"),
        ("rewards", "personal", "income", "crypto_income", "Crypto rewards and staking", None),
    ]
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, parent_id, origin, created_at) VALUES (?,?,?,?,?,?,'manual',?)",
                   [o + (now,) for o in others])
    db.executemany("INSERT INTO assets (id, kind, symbol, name) VALUES (?,?,?,?)", [
        ("USD", "currency", "USD", "US dollar"), ("security:1", "security", "ACME", "Acme Corp"),
        ("security:2", "security", "FBTC", "Fidelity Wise Origin Bitcoin Fund"), ("security:4", "security", None, "Untitled painting"),
        ("security:5", "security", "XGLD", "Example Gold Trust"), ("security:6", "security", "GDX", "VanEck Gold Miners ETF"),
        ("BTC", "crypto", "BTC", "Bitcoin"), ("ETH", "crypto", "ETH", "Ether"), ("NOPE", "crypto", "NOPE", "Unpriced coin"),
        ("MATIC", "crypto", "MATIC", "Polygon")])
    db.executemany("INSERT INTO prices VALUES (?,?,?,?,?)", [
        ("security:1", "2026-01-01T23:59:59Z", "5", "broker", "market"), ("security:1", "2026-02-01T23:59:59Z", "7", "broker", "market"),
        ("security:2", "2026-03-30T23:59:59Z", "60", "broker", "market"), ("security:4", "2021-05-01T23:59:59Z", "20", "broker", "market"),
        ("security:5", "2026-03-30T23:59:59Z", "50", "broker", "market"), ("security:6", "2026-03-30T23:59:59Z", "30", "broker", "market"),
        ("BTC", "2025-12-30T23:59:59Z", "90000", "earlier program", "recorded"),
        ("BTC", "2026-01-31T23:59:59Z", "100000", "Coinbase", "market"), ("BTC", "2026-02-28T23:59:59Z", "80000", "Coinbase", "market"),
        ("BTC", "2026-03-31T23:59:59Z", "70000", "Coinbase+Kraken", "market"),
        ("ETH", "2026-01-31T23:59:59Z", "3000", "Coinbase", "market"), ("ETH", "2026-02-28T23:59:59Z", "2000", "Coinbase", "market"),
        ("ETH", "2026-03-31T23:59:59Z", "2500", "Coinbase", "market"),
        ("MATIC", "2026-03-31T23:59:59Z", "0.5", "DefiLlama (coingecko:polygon)", "valuation")])
    db.commit()
    L = Ledger(db, actor="fixture")
    def post(day, kind, lines, **kw):
        return L.post(Entry(day, kind, kw.pop("origin", "manual"), lines, **kw))
    usd = lambda acct, amt: Line(acct, amt, "USD", amt)
    # opening balances
    post("2025-06-10", "opening", [usd("house", "500000"), usd("mortgage", "-200000"), usd("famloan", "-1000"),
                                   Line("open_p", "-299000")])
    post("2026-01-05", "opening", [Line("brk", "100", "security:1", "10"), usd("brk", "100.10"), Line("brk", "150", "security:5", "3"),
                                   Line("brk", "30", "security:6", "1"), Line("ira", "4500", "security:2", "100"),
                                   Line("art", "1000", "security:4", "100"), Line("open_p", "-5880.10")])
    post("2026-01-05", "opening", [Line("trust", "10", "security:1", "2"), Line("open_r", "-10")])
    post("2025-12-31", "opening", [Line("w1", "4000", "BTC", "0.4", network="bitcoin"), Line("w2", "3000", "ETH", "2"),
                                   Line("w2", "1", "NOPE", "5"), Line("ex", "0", "BTC", "1"), Line("open_p", "-7001")])
    post("2025-12-31", "opening", [Line("dw", "100", "ETH", "1", network="ethereum"), Line("open_a", "-100")])
    # household activity
    post("2026-01-15", "deposit", [usd("chk", "5000"), Line("salary", "-5000")], payee="Employer")
    post("2026-01-20", "payment", [usd("chk", "-120"), Line("groceries", "120")], payee="Market")
    post("2026-02-03", "refund", [usd("chk", "20"), Line("groceries", "-20")], payee="Market")
    post("2026-02-05", "payment", [usd("visa", "-300"), Line("fuel", "300")], payee="Gas")
    post("2026-02-07", "dividend", [usd("brk", "4.5"), Line("divs", "-4.5")])
    post("2026-03-10", "income", [Line("w1", "6000", "BTC", "0.1", network="bitcoin"), Line("rewards", "-6000")], origin="seed:crypto")
    post("2026-03-11", "transfer", [usd("ex", "250.25"), Line("transit", "-250.25")], link_id="k1")
    post("2026-03-11", "transfer", [usd("chk", "-250.25"), Line("transit", "250.25")], link_id="k1")
    # lots
    db.executemany("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, origin, created_at) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?)", [
                       ("l1", "w1", "BTC", "2020-01-01", "0.4", "4000", "0.4", "4000", "opening", now),
                       ("l2", "w1", "BTC", "2026-03-10", "0.1", "6000", "0.1", "6000", "income", now),
                       ("l3", "w2", "ETH", "2021-01-01", "2", "3000", "2", "3000", "opening", now),
                       ("l4", "w2", "NOPE", "2021-01-01", "5", "1", "5", "1", "opening", now),
                       ("l5", "ex", "BTC", "2022-01-01", "1", None, "1", None, "opening", now),
                       ("l6", "ira", "security:2", "2024-01-01", "100", "4500", "100", "4500", "purchase", now),
                       ("l7", "dw", "ETH", "2022-01-01", "1", "100", "1", "100", "opening", now)])
    db.executemany("INSERT INTO account_addresses VALUES (?,?,?,?)", [
        ("w1", "ethereum", "0xabc", None), ("w1", "polygon", "0xabc", None), ("w1", "bitcoin", "bc1q", None),
        ("dw", "ethereum", "0xacme", None)])
    db.commit()
    db.close()
    return path
