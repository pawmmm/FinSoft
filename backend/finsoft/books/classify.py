"""Classification rules: where an account sits and what a holding is."""

from dataclasses import dataclass

CRYPTO_KINDS = ("crypto_wallet", "crypto_exchange", "crypto_service")
CRYPTO_WALLETS = "rollup:crypto-wallets"


@dataclass(frozen=True)
class Placement:
    group: str
    subgroup: str
    rollup: str | None = None       # shown inside a combined account (e.g. Crypto Wallets)
    secures: str | None = None      # liability: id of the asset account it is secured by
    asset_class: str | None = None  # account-level asset class for non-cash holdings (art, startups)

    @property
    def path(self):
        return f"{self.group}/{self.subgroup}"


class Classifier:
    def __init__(self, settings):
        self.settings = settings
        self.crypto_name = settings.pattern("crypto_security_name")
        self.crypto_symbols = {s.upper() for s in settings["crypto_securities"]}
        self.gold_name = settings.pattern("gold_security_name")
        self.gold_symbols = {s.upper() for s in settings["gold_securities"]}

    def place(self, account):
        """Where an account sits: its own placement override, else the rules by kind and name."""
        kind = account["kind"]
        override, asset_class, secures = account.get("placement"), account.get("asset_class"), account.get("secured_by")
        retirement = bool(account.get("retirement"))      # marked per account (IRA, Roth, 401(k), pension…)
        if override:
            group, subgroup = override.split("/")
        elif kind in ("bank", "cash"):
            group, subgroup = "banking", "cash"
        elif kind == "credit_card":
            group, subgroup = "banking", "credit_cards"
        elif kind == "loan":
            group, subgroup = "property", "liabilities"
        elif kind in ("property", "vehicle", "gold", "asset"):
            group, subgroup = "property", "assets"
        elif retirement:
            group, subgroup = "investments", "retirement"
        elif kind in CRYPTO_KINDS:
            group, subgroup = "investments", "crypto"
        elif asset_class:
            group, subgroup = "investments", "unconventional"
        else:
            group, subgroup = "investments", "conventional"
        rollup = None
        if self.settings["roll_up_crypto_wallets"] and kind == "crypto_wallet" and subgroup == "crypto":
            rollup = CRYPTO_WALLETS
        return Placement(group, subgroup, rollup, secures if subgroup == "liabilities" else None, asset_class)

    def holding_class(self, placement, holding):
        """Asset class of one holding: cash, stocks, crypto, gold, startups, art — or 'property'."""
        if placement.group == "property":
            if placement.subgroup == "assets" or placement.secures:
                return "property"
            return "cash"                            # unsecured debt reduces cash
        if holding.kind == "cash":
            return "cash"
        if placement.asset_class:
            return placement.asset_class
        if holding.kind == "crypto":
            return "crypto"
        if (holding.symbol or "").upper() in self.crypto_symbols or self.crypto_name.search(holding.name or ""):
            return "crypto"
        if (holding.symbol or "").upper() in self.gold_symbols or self.gold_name.search(holding.name or ""):
            return "gold"
        return "stocks"

    @staticmethod
    def bucket(placement, property_kind=None):
        """Allocation bucket of an account: liquid, property_equity (real estate, less the loans secured by it),
        other_property (any other property, less its loans) or retirement. ``property_kind``: the kind of the property
        account (for a secured loan, of the property it is secured by)."""
        if placement.subgroup == "retirement":
            return "retirement"
        if placement.group == "property" and (placement.subgroup == "assets" or placement.secures):
            return "property_equity" if property_kind == "property" else "other_property"
        return "liquid"
