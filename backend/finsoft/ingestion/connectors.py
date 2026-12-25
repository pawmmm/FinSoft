"""Application provider factory. Source formats stay out of HTTP/browser code."""
from .cardano import CardanoAdapter
from .algorand import AlgorandAdapter
from .cosmos import CosmosAdapter
from .thorchain import ThorchainAdapter
from .cryptoapis import CryptoApisAdapter
from .hyperliquid import HyperliquidAdapter
from .solana import SolanaAdapter
from .tezos import TezosAdapter
from .utxo import UtxoAdapter


def adapter_for(provider, repository, *, source=None):
    if provider == 'tezos':
        return TezosAdapter()
    return {'solana': SolanaAdapter,
            'hyperliquid': HyperliquidAdapter,
            'utxo': UtxoAdapter, 'blockchair': UtxoAdapter, 'cryptoapis': CryptoApisAdapter,
            'cardano': CardanoAdapter, 'algorand': AlgorandAdapter, 'cosmos': CosmosAdapter,
            'thorchain': ThorchainAdapter}[provider](repository)
