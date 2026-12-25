"""Confirmed UTXO histories and local watch-only receive/change discovery."""
import re

from .domain import IngestionError, Page, Record
from .paging import rows_list
from .watch_only import derived_address

HASH = re.compile(r'[0-9a-f]{64}')
CHAINS = {'litecoin': 'litecoin', 'bitcoin_cash': 'bitcoin-cash', 'dash': 'dash', 'zcash': 'zcash'}
# keyless Esplora indexes; Bitcoin Cash is read from Haskoin (haskoin.py), Dash and Zcash from Blockchair (CHAINS)
ESPLORA = {'bitcoin': 'esplora', 'digibyte': 'esplora_digibyte', 'litecoin': 'esplora_litecoin'}
CHAIN_GENESIS = {'digibyte': '7497ea1b465eb39f1c8f507bc877078fe016d6fcb6dfad3a64c98dcc6e1e8496',
           'litecoin': '12a765e31ffd4059bada1e25190f6e98c99d9714d334efa41a195a7e7e04bfe2'}


class UtxoAdapter:
    def __init__(self, repository):
        self.repository = repository

    @staticmethod
    def esplora(source):
        """The keyless Esplora index of the source's chain; None for Blockchair (always for a keyed Blockchair source)."""
        return None if source['provider'] == 'blockchair' else ESPLORA.get(source['config']['network'])

    @staticmethod
    def haskoin(source):
        """Bitcoin Cash through the keyless Haskoin index (not a keyed Blockchair source)."""
        return source['provider'] != 'blockchair' and source['config']['network'] == 'bitcoin_cash'

    def prepare(self, source, plan, transport):
        config = source['config']
        if self.haskoin(source) and config.get('scope') != 'transactions':
            from . import haskoin
            return haskoin.prepare(source, plan, transport)
        if self.esplora(source):
            service = ESPLORA[config['network']]
            if config.get('scope') == 'transactions':
                from .bitcoin_verification import GENESIS
                genesis, _ = transport.public(service, '/block-height/0')
                if genesis != GENESIS:
                    raise IngestionError('wrong_network', 'The Bitcoin transaction proof endpoint does not match mainnet genesis.')
            if config['network'] in CHAIN_GENESIS:
                genesis, _ = transport.public(service, '/block-height/0')
                if genesis != CHAIN_GENESIS[config['network']]:
                    raise IngestionError('wrong_network', 'The explorer does not match the chain\'s mainnet genesis.')
            height, _ = transport.public(service, '/blocks/tip/height')
            if not isinstance(height, str) or not height.isdigit():
                raise IngestionError('invalid_response', 'The UTXO index omitted its chain height.')
            height = max(0, int(height) - 6)
            block_hash, _ = transport.public(service, '/block-height/' + str(height))
            if not HASH.fullmatch(block_hash):
                raise IngestionError('invalid_response', 'The UTXO index omitted a block hash.')
            anchor = {'network': config['network'], 'block_number': height, 'block_hash': block_hash, 'confirmation_lag': 6}
        else:
            value, _ = transport.public('blockchair', '/' + CHAINS[config['network']] + '/stats')
            if not isinstance(value, dict) or not isinstance(value.get('data'), dict) or not isinstance(value['data'].get('blocks'), int):
                raise IngestionError('invalid_response', 'The UTXO index omitted its chain height.')
            height = max(0, value['data']['blocks'] - 7)
            anchor = {'network': config['network'], 'block_number': height, 'provider_state': value.get('context', {}).get('state')}
        stream = 'bitcoin_transactions' if config.get('scope') == 'transactions' else 'addresses'
        return {**plan, 'prepared': True, 'ranges': {stream: [0, height]}, 'anchor': anchor}

    def page(self, source, job, stream, transport, unused=None):
        if source['config'].get('scope') == 'transactions':
            from .bitcoin_verification import transaction_page
            return transaction_page(source, job, stream, transport, unused or [])
        if self.haskoin(source):
            from . import haskoin
            return haskoin.page(self.repository, source, job, stream, transport)
        if not self.esplora(source):
            return self.blockchair_page(source, job, stream, transport)
        config, cursor, anchor = source['config'], stream['cursor'], job['plan']['anchor']
        service = ESPLORA[config['network']]
        branch, index = cursor.get('branch', 0), cursor.get('index', 0)
        address = derived_address(config, branch, index) if config.get('xpub') else config['address']
        if cursor.get('phase') != 'history':
            value, fetch = transport.public(service, '/address/' + address)
            if not isinstance(value, dict) or value.get('address') != address or not isinstance(value.get('chain_stats', {}).get('tx_count'), int):
                raise IngestionError('address_scope', 'The UTXO index did not return the requested address statistics.')
            used = value['chain_stats']['tx_count'] > 0
            record = Record('utxo_address', address + ':' + str(anchor['block_number']),
                            {'address': address, 'network': config['network'], 'derivation': {'branch': branch, 'index': index} if config.get('xpub') else None,
                             'observation': value, 'observation_scope': 'current_index_state_not_pinned_balance'}, fetch)
            return Page([record], {**cursor, 'phase': 'history', 'used': used})
        path = '/address/' + address + '/txs/chain' + ('/' + cursor['last_tx'] if cursor.get('last_tx') else '')
        values, fetch = transport.public(service, path)
        rows_list(values)
        records = []
        for row in values:
            status = row.get('status', {})
            if not HASH.fullmatch(str(row.get('txid', ''))) or status.get('confirmed') is not True or not isinstance(status.get('block_height'), int):
                raise IngestionError('invalid_response', 'The UTXO index returned an invalid confirmed transaction.')
            if config['network'] == 'digibyte' and not any(
                    entry.get('scriptpubkey_address') == address for entry in row.get('vout', [])) and not any(
                    (entry.get('prevout') or {}).get('scriptpubkey_address') == address for entry in row.get('vin', [])):
                raise IngestionError('address_scope', 'A DigiByte transaction does not touch the requested public address.')
            if status['block_height'] <= anchor['block_number']:
                records.append(Record('utxo_transaction', row['txid'], row, fetch, row['txid'], status['block_height']))
        if values:
            last = values[-1]['txid']
            if last == cursor.get('last_tx') or last in cursor.get('seen', []):
                raise IngestionError('pagination_stalled', 'The UTXO index repeated a transaction page.')
            return Page(records, {**cursor, 'last_tx': last, 'seen': cursor.get('seen', []) + [last]})
        current_hash, _ = transport.public(service, '/block-height/' + str(anchor['block_number']))
        if current_hash != anchor['block_hash']:
            raise IngestionError('reorg', 'The pinned UTXO block changed. Its history needs review.')
        if not config.get('xpub'):
            return Page([], cursor, True, 'provided_address_scope_only', False)
        unused_count = 0 if cursor.get('used') else cursor.get('unused', 0) + 1
        minimum = config.get('initial_index', 0) if branch == 0 else 0
        exhausted = unused_count >= config['gap_limit'] and index >= minimum + config['gap_limit'] - 1
        if exhausted and branch == 1:
            return Page([], {**cursor, 'unused': unused_count}, True, 'derived_receive_change_gap_limit', False)
        following = {'branch': 1, 'index': 0, 'unused': 0} if exhausted else {'branch': branch, 'index': index + 1, 'unused': unused_count}
        return Page([], following)

    def blockchair_page(self, source, job, stream, transport):
        config, cursor = source['config'], stream['cursor']
        chain, address = CHAINS[config['network']], config['address']
        references = self.repository.pending_values(source['id'], 'utxo_transaction_reference', 'utxo_transaction', 1)
        pending = references[0]['txid'] if references else None
        if pending:
            value, index = transport.public('blockchair', '/' + chain + '/dashboards/transaction/' + pending)
            data = value.get('data', {}).get(pending) if isinstance(value, dict) else None
            if not isinstance(data, dict) or not isinstance(data.get('transaction'), dict):
                raise IngestionError('transaction_missing', 'The UTXO index omitted a referenced transaction.')
            block = data['transaction'].get('block_id')
            if not isinstance(block, int) or block < 0:
                raise IngestionError('transaction_unconfirmed', 'A referenced UTXO transaction is not confirmed.')
            return Page([Record('utxo_transaction', pending, {'txid': pending, 'network': config['network'], **data}, index, pending, block)], cursor)
        offset = cursor.get('offset', 0)
        value, index = transport.public('blockchair', '/' + chain + '/dashboards/address/' + address, {'limit': 1000, 'offset': offset})
        data = value.get('data') if isinstance(value, dict) else None
        if not isinstance(data, dict):
            raise IngestionError('invalid_response', 'The UTXO index omitted its address envelope.')
        details = data.get(address) or data.get(address.removeprefix('bitcoincash:'))
        if not isinstance(details, dict) or not isinstance(details.get('transactions'), list):
            raise IngestionError('address_scope', 'The UTXO index did not confirm the requested address history.')
        txids = details['transactions']
        if any(not isinstance(x, str) or not HASH.fullmatch(x) for x in txids):
            raise IngestionError('record_identity', 'The UTXO index returned an invalid transaction hash.')
        if txids and txids[-1] == cursor.get('last_tx'):
            raise IngestionError('pagination_stalled', 'The UTXO index ignored the address-history offset.')
        records = [Record('utxo_transaction_reference', tx, {'txid': tx, 'address': address, 'network': config['network']}, index) for tx in txids]
        if offset == 0:
            records.append(Record('utxo_address', address + ':' + transport.fetches[index].requested_at,
                                  {'address': address, 'network': config['network'], 'observation': details.get('address'), 'provider_context': value.get('context')}, index))
        return Page(records, {'offset': offset + len(txids), 'last_tx': txids[-1]} if txids else cursor,
                    not txids, 'provided_address_scope_needs_finality_review', False)
