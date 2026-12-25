"""Starting a full-history sync for a wallet: one the owner just named as theirs in an answer, or added on Sources."""

from pydantic import ValidationError

from ..ingestion.configuration import CONFIGS
from ..ingestion.domain import NETWORKS
from ..ingestion.service import InfuraConfig, JobInput, SourceInput
from .model import family

# The chains a wallet can be synced on by address: EVM chains the sync store knows, Solana, and the Bitcoin
# family it reads by address (Esplora or Blockchair; Zcash transparent addresses only).
UTXO_BY_ADDRESS = ("bitcoin", "litecoin", "bitcoin_cash", "dash", "zcash", "digibyte")
HISTORY_NETWORKS = (*NETWORKS, "solana", *UTXO_BY_ADDRESS)


def history_source(network, address):
    """(provider, configuration) of the sync source that reads a wallet's history on ``network``, or None for
    a chain FinSoft cannot sync yet."""
    if family(network) == "evm" and network in NETWORKS:
        public = bool(NETWORKS[network].get("public_rpc"))
        return ("evm_public" if public else "infura",
                {"network": network, "address": address, "from_block": 0, "native_history": "disabled", "indexed_history": True})
    if network == "solana":
        return "solana", {"network": "solana", "address": address}
    if network in UTXO_BY_ADDRESS:
        return "utxo", {"network": network, "address": address, "gap_limit": 20, "initial_index": 0,
                        "script_type": "native_segwit", "xpub": None}
    return None


def check_address(network, address):
    """Raise ValueError unless ``address`` is a public address the sync store accepts on ``network``."""
    found = history_source(network, address)
    if found is None:
        raise ValueError(f"FinSoft cannot sync wallets on {network} yet")
    provider, config = found
    model = InfuraConfig if provider in ("infura", "evm_public") else CONFIGS[provider]
    try:
        model.model_validate(config)
    except ValidationError:
        raise ValueError(f"That is not a valid {network} address") from None


def start_history(sync, account_name, network, address):
    """Create the wallet's sync source on its chain and queue its full history. Returns the source id, or
    None for a chain FinSoft cannot sync yet (the owner is told on the Sources page)."""
    found = history_source(network, address)
    if found is None:
        return None
    provider, config = found
    credential = None
    if provider in ("infura", "solana"):
        # one credential for every wallet: one with a key, else the one that waits for it (never a second one)
        found = [c for c in sync.repository.credentials() if c["provider"] == "infura"]
        credential = next((c["id"] for c in sorted(found, key=lambda c: not c["configured"])), None)
    source = sync.create_source(SourceInput(label=f"{account_name} · {network}", provider=provider, credential_id=credential, config=config))
    sync.create_job(source["id"], JobInput(mode="backfill"))
    return source["id"]
