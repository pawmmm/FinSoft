"""What a feed hands to classification: one transaction of one of the owner's accounts."""

from dataclasses import asdict, dataclass, field
from decimal import Decimal

EVM_NETWORKS = {"ethereum", "base", "polygon", "arbitrum", "optimism", "binance-smart-chain", "monad", "mantle",
                "opbnb", "zksync", "manta-pacific", "avalanche", "linea", "scroll", "blast", "gnosis"}


def family(network):
    """Networks whose addresses are the same keys (an EVM address is the same wallet on every EVM chain)."""
    return "evm" if network in EVM_NETWORKS else network


@dataclass
class Movement:
    asset: str                 # an asset id, or 'contract:<network>:<address>' for a token not yet known
    quantity: Decimal          # signed: + received, − sent
    role: str = "principal"    # principal | fee
    counterparty: str | None = None
    token: str | None = None   # the token the movement was recorded in (contract id)
    units: str = "whole"       # whole | base (raw token units, for tokens without known decimals)


@dataclass
class Tx:
    network: str
    tx_hash: str
    occurred_at: str           # ISO UTC
    account_id: str
    source_id: str | None
    movements: list = field(default_factory=list)
    failed: bool = False
    note: str | None = None    # e.g. 'not decoded: cosmos'
    kind: str = "ok"           # ok | incomplete (its details not synced yet) | unsupported (no decoder for the chain)

    def payload(self):
        out = asdict(self)
        out["movements"] = [{**m, "quantity": str(m["quantity"])} for m in out["movements"]]
        return out

    @property
    def principal(self):
        return [m for m in self.movements if m.role == "principal" and m.quantity != 0]

    @property
    def fees(self):
        return [m for m in self.movements if m.role == "fee" and m.quantity != 0]
