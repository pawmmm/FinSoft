"""The price feed: hourly prices for the crypto assets the books hold, from DefiLlama (public, no key).

Which price id an asset uses: the ledger setting ``price_ids`` ({asset: 'coingecko:<id>' or
'<chain>:<contract>'}), else the id its earlier valuation prices came from, else a short list of major
coins below. Stablecoins are valued at face and not fetched. A first price more than 3× away from the
asset's last known price is refused (a wrong id must not become a price). Days missing since the last
price (up to 30) are filled with that day's price, stored as the day's close.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx

from ..ledger import store
from ..ledger.read import STABLE
from ..ledger.store import Ledger

HOST = "coins.llama.fi"
MAJOR = {"BTC": "coingecko:bitcoin", "ETH": "coingecko:ethereum", "SOL": "coingecko:solana", "ADA": "coingecko:cardano",
         "ALGO": "coingecko:algorand", "BNB": "coingecko:binancecoin", "DGB": "coingecko:digibyte", "LTC": "coingecko:litecoin",
         "XTZ": "coingecko:tezos", "ZEC": "coingecko:zcash", "TAO": "coingecko:bittensor", "HNT": "coingecko:helium",
         "WLD": "coingecko:worldcoin-wld", "MATIC": "coingecko:polygon-ecosystem-token", "JUP": "coingecko:jupiter-exchange-solana",
         "BCH": "coingecko:bitcoin-cash", "DOGE": "coingecko:dogecoin", "DASH": "coingecko:dash", "ATOM": "coingecko:cosmos",
         "AVAX": "coingecko:avalanche-2", "DOT": "coingecko:polkadot", "LINK": "coingecko:chainlink", "UNI": "coingecko:uniswap",
         "AAVE": "coingecko:aave", "RUNE": "coingecko:thorchain", "NEAR": "coingecko:near", "XRP": "coingecko:ripple"}
MAX_GAP_DAYS = 30
BATCH = 40


def hour(at):
    return at.replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


class PriceFeed:
    def __init__(self, ledger_path, transport=None, now=None):
        self.ledger_path, self.transport = ledger_path, transport
        self.now = now or (lambda: datetime.now(timezone.utc))

    def _client(self):
        return httpx.Client(base_url=f"https://{HOST}", timeout=20, transport=self.transport,
                            headers={"User-Agent": "FinSoft price feed"})

    def targets(self, db):
        """{asset: (price id, grade, last price day, last price)} for the crypto assets held."""
        overrides = json.loads((db.execute("SELECT value FROM settings WHERE name = 'price_ids'").fetchone() or ["{}"])[0])
        held = {r[0] for r in db.execute("SELECT DISTINCT asset_id FROM lots WHERE CAST(quantity AS REAL) > 0")}
        held |= {r[0] for r in db.execute("SELECT asset_id FROM lines WHERE asset_id IS NOT NULL AND quantity IS NOT NULL "
                                          "GROUP BY account_id, asset_id HAVING sum(CAST(quantity AS REAL)) > 0")}
        assets = {r[0]: r[1] for r in db.execute("SELECT id, symbol FROM assets WHERE kind = 'crypto' AND excluded IS NULL")}
        out = {}
        for asset in sorted(held & set(assets)):
            if (assets[asset] or asset) in STABLE:
                continue
            learned = None
            for (source,) in db.execute("SELECT DISTINCT source FROM prices WHERE asset_id = ? AND source LIKE '%(%' ORDER BY source", (asset,)):
                learned = re.search(r"\((.+)\)", source).group(1)
            key = overrides.get(asset) or learned or MAJOR.get(asset)
            if not key:
                continue
            grades = {g for (g,) in db.execute("SELECT DISTINCT grade FROM prices WHERE asset_id = ?", (asset,))}
            last = db.execute("SELECT at, price FROM prices WHERE asset_id = ? AND grade != 'recorded' ORDER BY at DESC LIMIT 1", (asset,)).fetchone()
            out[asset] = (key, "market" if "market" in grades or not grades else "valuation",
                          last[0][:10] if last else None, Decimal(last[1]) if last else None)
        return out

    def run(self):
        """Fetch and store prices. Returns {stored, refused, missing}."""
        db = store.connect(self.ledger_path)
        stored, refused, missing = 0, [], []
        try:
            targets = self.targets(db)
            at = self.now()
            today = at.date()
            rows = []
            with self._client() as client:
                keys = sorted({t[0] for t in targets.values()})
                current = {}
                for i in range(0, len(keys), BATCH):
                    response = client.get("/prices/current/" + ",".join(keys[i:i + BATCH]))
                    response.raise_for_status()
                    current.update(response.json().get("coins", {}))
                for asset, (key, grade, last_day, last_price) in targets.items():
                    found = current.get(key)
                    if not found or found.get("price") in (None, 0):
                        missing.append(asset)
                        continue
                    price = Decimal(str(found["price"]))
                    if last_price and (price > last_price * 3 or price * 3 < last_price):
                        refused.append({"asset": asset, "id": key, "price": str(price), "last": str(last_price)})
                        continue
                    rows.append((asset, hour(at), str(price), f"DefiLlama ({key})", grade))
                    if last_day:                                  # fill missing daily closes
                        day = max(datetime.fromisoformat(last_day).date() + timedelta(days=1), today - timedelta(days=MAX_GAP_DAYS))
                        while day < today:
                            stamp = int(datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc).timestamp())
                            past = client.get(f"/prices/historical/{stamp}/{key}")
                            if past.status_code == 200 and (value := past.json().get("coins", {}).get(key, {}).get("price")):
                                rows.append((asset, f"{day.isoformat()}T23:59:59Z", str(Decimal(str(value))), f"DefiLlama ({key})", grade))
                            day += timedelta(days=1)
            with db:
                for row in rows:
                    db.execute("INSERT OR REPLACE INTO prices VALUES (?,?,?,?,?)", row)
                stored = len(rows)
                Ledger(db, "price feed").log("prices", None, {"stored": stored, "refused": refused, "missing": missing})
            return {"stored": stored, "refused": refused, "missing": missing}
        finally:
            db.close()
