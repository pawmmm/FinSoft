"""Books view settings: generic classification knowledge (crypto and gold ETFs, the crypto wallet
roll-up). Books, the entities they combine, and each account's placement, asset class, secured debt and
retirement mark are data in the ledger (``books``, ``book_entities``, ``accounts``). A
ledger's ``settings`` row ``books_view`` may override any key below; unknown keys are refused."""

import re
from dataclasses import dataclass, field

DEFAULTS = {
    # securities counted as crypto (spot crypto ETFs and trusts)
    "crypto_securities": ["FBTC", "IBIT", "GBTC", "BTC", "ETH", "ETHE", "ETHA", "FETH", "BITB", "ARKB", "HODL",
                          "BTCO", "EZBC", "BRRR", "BTCW", "ETHW", "ETHV", "EZET", "QETH", "CETH", "BITO", "BSOL",
                          "GSOL", "SOLZ", "BITW", "GDLC"],
    "crypto_security_name": r"\b(bitcoin|ethereum|ether|solana|crypto)\b",
    # securities counted as gold (gold ETFs and trusts; gold miners stay stocks)
    "gold_securities": ["GLD", "GLDM", "IAU", "IAUM", "SGOL", "BAR", "AAAU", "OUNZ", "PHYS", "UGL"],
    "gold_security_name": r"\bgold\b(?!.*\bminers?\b)",
    # self-custody crypto wallets are shown as one "Crypto Wallets" account
    "roll_up_crypto_wallets": True,
}


@dataclass(frozen=True)
class Book:
    id: str
    name: str
    kind: str                       # 'personal' or 'company'
    owners: tuple[str, ...]


@dataclass
class Settings:
    values: dict = field(default_factory=lambda: dict(DEFAULTS))

    def __getitem__(self, key):
        return self.values[key]

    def pattern(self, key):
        return re.compile(self.values[key], re.IGNORECASE)


def load_settings(overrides=None):
    settings = Settings()
    for key, value in (overrides or {}).items():
        if key not in DEFAULTS:
            raise ValueError(f"Unknown books setting: {key}")
        settings.values[key] = value
    return settings
