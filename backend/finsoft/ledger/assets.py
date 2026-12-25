"""How assets are shown."""

# Coins renamed 1:1 (same coin, new ticker): the ledger keeps the original id; holdings show the current
# ticker and name with the former ticker.
RENAMED = {"MATIC": ("POL", "Polygon"), "KLAY": ("KAIA", "Kaia"), "EOS": ("A", "Vaulta")}


def display(coin):
    """(ticker, name) to show for a coin id: the current ticker of a renamed coin, else None."""
    if coin in RENAMED:
        ticker, name = RENAMED[coin]
        return ticker, f"{name} (formerly {coin})"
    return None
