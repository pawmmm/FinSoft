"""Bitcoin Cash through the keyless Haskoin index (api.haskoin.com): one public address, or an account extended
public key whose receive/change addresses are derived here and asked about in batches (the key never leaves).

A batch is one balance request for ``gap_limit`` addresses; the addresses with history then get their transaction
list (paged), and every listed transaction up to the pinned block is fetched once. Discovery on a branch stops at
the first batch with no used address, so at least ``gap_limit`` unused addresses follow the last used one."""
import re

from .domain import IngestionError, Page, Record
from .watch_only import derived_address

SERVICE = 'haskoin_bch'
HASH = re.compile(r'[0-9a-f]{64}')
ADDRESS = re.compile(r'(?:bitcoincash:)?[qp][02-9ac-hj-np-z]{41}|[13][1-9A-HJ-NP-Za-km-z]{25,34}')
GENESIS = '000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f'   # shared with Bitcoin
PAGE = 500


def _block_hash(transport, height):
    value, _ = transport.public(SERVICE, '/block/height/' + str(height))
    block = value[0] if isinstance(value, list) and value else None
    if not isinstance(block, dict) or block.get('height') != height or not HASH.fullmatch(str(block.get('hash', ''))):
        raise IngestionError('invalid_response', 'The Bitcoin Cash index omitted a block hash.')
    return block['hash']


def prepare(source, plan, transport):
    if _block_hash(transport, 0) != GENESIS:
        raise IngestionError('wrong_network', 'The Bitcoin Cash index does not match mainnet genesis.')
    best, _ = transport.public(SERVICE, '/block/best')
    if not isinstance(best, dict) or not isinstance(best.get('height'), int):
        raise IngestionError('invalid_response', 'The Bitcoin Cash index omitted its chain height.')
    height = max(0, best['height'] - 6)
    anchor = {'network': 'bitcoin_cash', 'block_number': height, 'block_hash': _block_hash(transport, height), 'confirmation_lag': 6}
    return {**plan, 'prepared': True, 'ranges': {'addresses': [0, height]}, 'anchor': anchor}


def _addresses(config, cursor):
    if not config.get('xpub'):
        return [config['address']]
    branch, index = cursor.get('branch', 0), cursor.get('index', config.get('initial_index', 0) if cursor.get('branch', 0) == 0 else 0)
    return [derived_address(config, branch, i) for i in range(index, index + config['gap_limit'])]


def _joined(addresses):
    if not addresses or any(not ADDRESS.fullmatch(a) for a in addresses):
        raise ValueError('Only public Bitcoin Cash addresses can be sent to the index')
    return ','.join(addresses)


def page(repository, source, job, stream, transport):
    config, cursor, anchor = source['config'], stream['cursor'], job['plan']['anchor']
    pending = repository.pending_values(source['id'], 'utxo_transaction_reference', 'utxo_transaction', 1)
    if pending:                                       # every listed transaction is fetched once, before moving on
        txid = pending[0]['txid']
        value, fetch = transport.public(SERVICE, '/transaction/' + txid)
        block = (value or {}).get('block') if isinstance(value, dict) else None
        if not isinstance(value, dict) or value.get('txid') != txid or not isinstance(block, dict) or not isinstance(block.get('height'), int):
            raise IngestionError('transaction_missing', 'The Bitcoin Cash index omitted a referenced confirmed transaction.')
        if not isinstance(value.get('inputs'), list) or not isinstance(value.get('outputs'), list):
            raise IngestionError('invalid_response', 'The Bitcoin Cash index omitted a transaction\'s inputs or outputs.')
        return Page([Record('utxo_transaction', txid, {'network': 'bitcoin_cash', **value}, fetch, txid, block['height'])], cursor, checkpoint=False)
    if cursor.get('history'):                         # the used addresses of the last batch: their transactions, paged
        offset = cursor.get('offset', 0)
        values, fetch = transport.public(SERVICE, '/address/transactions',
                                         {'addresses': _joined(cursor['history']), 'limit': PAGE, 'offset': offset})
        if not isinstance(values, list) or any(not isinstance(v, dict) or not HASH.fullmatch(str(v.get('txid', ''))) for v in values):
            raise IngestionError('invalid_response', 'The Bitcoin Cash index returned an invalid transaction list.')
        records = [Record('utxo_transaction_reference', v['txid'], {'txid': v['txid'], 'network': 'bitcoin_cash'}, fetch)
                   for v in values if isinstance(v.get('block'), dict) and isinstance(v['block'].get('height'), int)
                   and v['block']['height'] <= anchor['block_number']]
        following = {**cursor, 'offset': offset + len(values)} if len(values) == PAGE else {
            k: v for k, v in cursor.items() if k not in ('history', 'offset')}
        return Page(records, following, checkpoint=False)
    if cursor.get('finished'):
        if _block_hash(transport, anchor['block_number']) != anchor['block_hash']:
            raise IngestionError('reorg', 'The pinned Bitcoin Cash block changed. Its history needs review.')
        reason = 'derived_receive_change_gap_limit' if config.get('xpub') else 'provided_address_scope_only'
        return Page([], cursor, True, reason, False)
    addresses = _addresses(config, cursor)
    values, fetch = transport.public(SERVICE, '/address/balances', {'addresses': _joined(addresses)})
    norm = lambda a: a.split(':')[-1]
    if not isinstance(values, list) or sorted(norm(str((v or {}).get('address'))) for v in values) != sorted(norm(a) for a in addresses):
        raise IngestionError('address_scope', 'The Bitcoin Cash index did not return the requested addresses.')
    if any(not isinstance(v.get('txs'), int) for v in values):
        raise IngestionError('invalid_response', 'The Bitcoin Cash index omitted an address\'s transaction count.')
    branch = cursor.get('branch', 0)
    start = cursor.get('index', config.get('initial_index', 0) if branch == 0 else 0)
    records = [Record('utxo_address', v['address'] + ':' + str(anchor['block_number']),
                      {'address': v['address'], 'network': 'bitcoin_cash',
                       'derivation': {'branch': branch, 'index': start + addresses.index(next(a for a in addresses if norm(a) == norm(v['address'])))}
                       if config.get('xpub') else None,
                       'observation': v, 'observation_scope': 'current_index_state_not_pinned_balance'}, fetch) for v in values]
    used = [v['address'] for v in values if v['txs'] > 0]
    if config.get('xpub') and used:
        following = {'branch': branch, 'index': start + len(addresses), 'history': used}
    elif config.get('xpub') and branch == 0:
        following = {'branch': 1, 'index': 0}
    else:
        following = {'finished': True, **({'history': used} if used else {})}
    return Page(records, following, checkpoint=False)
