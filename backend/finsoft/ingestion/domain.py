from dataclasses import dataclass, field
from datetime import datetime, timezone
import json


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True, ensure_ascii=True, allow_nan=False)


class IngestionError(Exception):
    """Only safe, predefined messages may cross the service boundary."""
    def __init__(self, code, message, retryable=False):
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable


class LogQueryUnavailable(IngestionError):
    """A bounded log request exhausted exact temporary-error retries."""
    def __init__(self):
        super().__init__('provider_busy',
            'The RPC service could not complete this log query. The saved block remains unchanged.', True)


@dataclass
class Fetch:
    request: dict
    body: bytes
    status: int
    content_type: str = 'application/json'
    requested_at: str = field(default_factory=now)


@dataclass
class Record:
    family: str
    external_id: str
    value: dict
    fetch_index: int
    tx_hash: str | None = None
    block_number: int | None = None


@dataclass
class Page:
    records: list[Record]
    cursor: dict
    done: bool = False
    coverage_status: str = 'fetched_provider_range'
    checkpoint: bool = True
    checkpoint_anchor: dict | None = None


@dataclass
class Preparation:
    plan: dict
    records: list[Record] = field(default_factory=list)


NETWORKS = {
    'ethereum': {'chain_id': 1, 'label': 'Ethereum', 'host': 'mainnet.infura.io'},
    # log_discovery: no free address index (Blockscout charges for Base, Routescan does not cover it), so token
    # history comes from grouped Transfer-log discovery; every wallet on it belongs to a discovery group
    'base': {'chain_id': 8453, 'label': 'Base', 'host': 'base-mainnet.infura.io', 'log_discovery': True},
    'polygon': {'chain_id': 137, 'label': 'Polygon', 'host': 'polygon-mainnet.infura.io'},
    'arbitrum': {'chain_id': 42161, 'label': 'Arbitrum One', 'host': 'arbitrum-mainnet.infura.io'},
    'optimism': {'chain_id': 10, 'label': 'Optimism', 'host': 'optimism-mainnet.infura.io'},
    'binance-smart-chain': {'chain_id': 56, 'label': 'BNB Smart Chain', 'host': 'bsc-mainnet.infura.io'},
    'opbnb': {'chain_id': 204, 'label': 'opBNB', 'host': 'opbnb-mainnet.infura.io'},
    'zksync': {'chain_id': 324, 'label': 'zkSync Era', 'host': 'zksync-mainnet.infura.io'},
    'mantle': {'chain_id': 5000, 'label': 'Mantle', 'host': 'mantle-mainnet.infura.io'},
    'manta-pacific': {'chain_id': 169, 'label': 'Manta Pacific', 'host': 'pacific-rpc.manta.network', 'public_rpc': 'https://pacific-rpc.manta.network/http'},
    'monad': {'chain_id': 143, 'label': 'Monad', 'host': 'monad-mainnet.infura.io',
              'finality_rpc': 'https://rpc.monad.xyz',
              'trace_rpc': 'https://rpc.monad.xyz',
              'genesis_hash': '0x0c47353304f22b1c15706367d739b850cda80b5c87bbc335014fef3d88deaac9'},
}

CREDENTIAL_PROVIDERS = {'solana': 'infura'}
PUBLIC_PROVIDERS = {'evm_public', 'tezos', 'utxo', 'cardano', 'algorand', 'cosmos', 'thorchain', 'hyperliquid'}

LIMITATIONS = {
    'infura': [
        'ERC-20/721 Transfer logs and native balance/nonce observations are supported. ERC-1155, rebases and protocol-specific events need additional coverage.',
        'Native history depends on the selected trace or block-scan method. Token logs alone do not establish native or failed-transaction coverage.',
        'Receipts are collected for discovered transactions. These records do not prove complete wallet history, balances or costs.',
    ],
}
LIMITATIONS.update({
    'solana': ['Finalized owner and discovered token-account history, raw transactions and state observations. Closed token accounts and provider retention require validation; parsed values are not tax classifications.'],
    'tezos': ['TzKT operations and token transfers are indexed observations. Protocol-specific decoding and independent balance replay remain pending.'],
    'utxo': ['Confirmed address histories and locally derived receive/change addresses. A gap limit or a supplied single address does not prove every historical wallet address was provided.'],
    'cardano': ['Address and associated stake-account discovery plus raw transaction/reward evidence. Other payment/stake credentials may require additional public wallet descriptors.'],
    'algorand': ['Nodely archival mainnet indexer history and account state at a pinned round. Inner transactions, account closes, ASA identity, implicit rewards and rekeyed control require separate ledger review.'],
    'cosmos': ['Citizen Web3 mainnet epoch archive transaction searches with encoded-byte hashes and containing block verification. Address indexes, genesis transitions, staking rewards/slashes and bank/staked state need independent coverage; raw evidence is not yet a tax classification.'],
    'thorchain': ['Separate mainnet era address indexes with encoded transaction, block and execution checks. Legacy-era access, pruned indexes, protocol summaries, genesis migrations, fees and USD costs remain explicit independent scopes.'],
    'manual': ['This source needs a local export or supported private viewing access. Public identifiers alone do not establish its history.'],
    'hyperliquid': ['Public HyperCore fills, funding and ledger/staking observations. Provider retention, subaccounts and additional DEX/vault scopes require comparison; a perpetual position is not spot-asset inventory.'],
})


LIMITATIONS['evm_public'] = LIMITATIONS['infura']
LIMITATIONS['blockchair'] = LIMITATIONS['utxo']
LIMITATIONS['cryptoapis'] = [
    'Public address histories require provider-side indexing. Starting sync registers the selected address with Crypto APIs and consumes provider credits.',
    'Extended public keys remain local. Litecoin/BCH receive/change scans send individual derived addresses only. A bounded scan or unverified empty history does not establish complete wallet coverage.',
    'Current confirmed balances are individual-address observations, not balances pinned to the historical cutoff. Other accounts, address types and independent replay still require review.',
]


def streams_for(source):
    if source['provider'] == 'thorchain':
        from .thorchain import ERAS
        return [ERAS[e]['stream'] for e in source['config']['eras']] + ['state', 'protocol', 'scope']
    if source['config'].get('scope') == 'transactions':
        return (['bitcoin_transactions'] if source['provider'] == 'utxo' else
                ['known_transactions'] if source['provider'] in ('cardano','solana') else ['rpc_transactions'])
    if source['provider'] == 'cryptoapis' and source['config'].get('xpub'):
        return ['addresses']
    extra = {
        'solana': ['discovery', 'signatures', 'transactions', 'state'],
        'tezos': ['operations', 'token_transfers', 'state'],
        'utxo': ['addresses'], 'blockchair': ['addresses'],
        'cryptoapis': ['indexing', 'transactions', 'state'],
        'cardano': ['discovery', 'transactions', 'details', 'rewards', 'state'],
        'algorand': ['transactions', 'state'],
        'cosmos': ['transactions', 'scope'],
        'hyperliquid': ['fills', 'funding', 'ledger', 'staking_history', 'staking_rewards', 'state'],
    }
    if source['provider'] in extra:
        return extra[source['provider']]
    # Earlier registered EVM sources omitted this default. Opening a new job
    # must not turn that omission into an unbounded native block scan.
    native = source['config'].get('native_history', 'disabled')
    discovery = ['indexed_transactions', 'indexed_internal', 'indexed_tokens'] if source['config'].get('indexed_history') else ['token_logs']
    # Indexed internal transfers also need the original execution tree. The
    # Ethereum Infura path is live-verified; other networks retain explicit
    # verify_calls support and their existing access/coverage qualifications.
    calls = ['rpc_calls'] if source['config'].get('indexed_history') and source['config'].get('network') == 'ethereum' else []
    if native == 'protocol_logs':
        return discovery + ['polygon_native_logs','rpc_transactions','state']
    if native == 'nonce':
        return discovery + ['nonce_transactions','rpc_transactions'] + calls + ['state']
    proof = 'rpc_transactions' if source['config'].get('indexed_history') else 'receipts'
    return discovery + ([native] if native != 'disabled' else []) + [proof] + calls + ['state']
