"""Mainnet address indexes discover transactions; RPC receipts retain event IDs."""
import hashlib
import re

from .domain import IngestionError, NETWORKS, Page, Record, encode
from .paging import coverage_gap, rows_list
from .public_http import BLOCKSCOUT


def indexed_page(source, job, stream, transport):
    network, address = source['config']['network'], source['config']['address']
    name, cursor = stream['name'], stream['cursor']
    start, end = job['plan']['ranges'][name]
    engine = cursor.get('engine') or ('blockscout' if network in BLOCKSCOUT else 'routescan')
    if engine == 'blockscout':
        suffix = {'indexed_transactions': 'transactions', 'indexed_internal': 'internal-transactions', 'indexed_tokens': 'token-transfers'}[name]
        params = cursor.get('parameters') or {}
        if not isinstance(params, dict) or len(params) > 30 or any(not re.fullmatch(r'[a-zA-Z0-9_]+', k) for k in params):
            raise IngestionError('pagination_shape', 'The address index returned unsafe page parameters.')
        try:
            result, index = transport.public('blockscout:' + network, '/api/v2/addresses/' + address + '/' + suffix, params)
        except IngestionError as error:
            if error.code in {'request_budget', 'credential_echo', 'blockscout_access', 'credentials_invalid'}:
                raise
            if cursor.get('engine'):
                raise
            # A different index is tried from the start, never with a cursor
            # borrowed from the first provider.
            return Page([], {'engine': 'routescan'})
        if not isinstance(result, dict) or 'next_page_params' not in result:
            raise IngestionError('pagination_shape', 'Blockscout omitted its pagination envelope.')
        rows = rows_list(result.get('items'))
        following = result['next_page_params']
        fingerprint = hashlib.sha256(encode(rows).encode()).hexdigest()
        if following is not None and (not isinstance(following, dict) or not rows or following == params or fingerprint == cursor.get('signature')):
            raise IngestionError('pagination_stalled', 'Blockscout repeated a history page.')
        records = records_for(rows, source, name, index, start, end, 'blockscout', encode(params))
        return Page(records, {'engine': engine, 'parameters': following or {}, 'signature': fingerprint}, following is None)
    # Etherscan-compatible indexes cap the result window. Split at the cap,
    # retaining every already-fetched observation and querying both halves.
    pending = cursor.get('pending') or [[start, end]]
    low, high = pending[0]
    page = cursor.get('page', 1)
    if page > 10:
        if low == high:
            raise IngestionError('range_limit', 'One indexed block reached the provider cap; history remains incomplete.')
        mid = (low + high)//2
        return Page([], {'engine': engine, 'pending': [[low, mid], [mid + 1, high]] + pending[1:],
                         'page': 1, 'action': cursor.get('action', 0)})
    actions = ['tokentx', 'tokennfttx', 'token1155tx'] if name == 'indexed_tokens' else [('txlist' if name == 'indexed_transactions' else 'txlistinternal')]
    action_index = cursor.get('action', 0)
    params = {'module': 'account', 'action': actions[action_index], 'address': address, 'startblock': low,
              'endblock': high, 'page': page, 'offset': 1000, 'sort': 'asc'}
    try:
        result, index = transport.public('routescan', '/v2/network/mainnet/evm/' + str(NETWORKS[network]['chain_id']) + '/etherscan/api', params)
    except IngestionError as error:
        if error.code in {'request_budget', 'credential_echo'}:
            raise
        if page != 1 or low != start:
            raise
        return coverage_gap(name, 'Public address indexes are unavailable for this network. Native/token discovery needs another index or an explicitly budgeted RPC scan.', transport,
                            len(transport.fetches)-1 if transport.fetches else None)
    if not isinstance(result, dict):
        raise IngestionError('invalid_response', 'The address index returned an invalid envelope.')
    rows = result.get('result')
    empty = result.get('status') == '0' and isinstance(rows, list) and not rows and 'no transaction' in str(result.get('message', '')).lower()
    if result.get('status') != '1' and not empty:
        return coverage_gap(name + ':' + actions[action_index], 'The public index did not confirm this address-history method or network. No empty history was inferred.', transport, index)
    rows_list(rows)
    fingerprint = hashlib.sha256(encode(rows).encode()).hexdigest()
    if rows and page > 1 and fingerprint == cursor.get('signature'):
        raise IngestionError('pagination_stalled', 'The address index repeated a page.')
    records = records_for(rows, source, name, index, low, high, 'routescan', str(page))
    if rows:
        return Page(records, {'engine': engine, 'pending': pending, 'page': page + 1, 'action': action_index, 'signature': fingerprint})
    if len(pending) > 1:
        return Page([], {'engine': engine, 'pending': pending[1:], 'page': 1, 'action': action_index})
    if action_index + 1 < len(actions):
        return Page([], {'engine': engine, 'pending': [[start, end]], 'page': 1, 'action': action_index + 1})
    return Page([], {}, True)


def records_for(rows, source, name, index, start, end, engine, page_key):
    records, occurrences = [], {}
    chain = NETWORKS[source['config']['network']]['chain_id']
    family = {'indexed_transactions': 'evm_index_transaction', 'indexed_internal': 'evm_index_internal', 'indexed_tokens': 'evm_index_token'}[name]
    for row in rows:
        tx = row.get('transaction_hash') or row.get('hash')
        block = row.get('block_number', row.get('blockNumber'))
        if not isinstance(tx, str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}', tx):
            raise IngestionError('record_identity', 'An indexed transaction lacks a valid hash.')
        if block is None and row.get('result') in ('pending', 'dropped/replaced'):
            continue  # Not in a block (Blockscout lists the mempool too): read once it is confirmed.
        try:
            block = int(block)
        except (ValueError, TypeError):
            raise IngestionError('record_identity', 'An indexed transaction lacks a block height.') from None
        if block > end:
            continue  # The index can be newer than the pinned finalized RPC block.
        if block < start:
            continue
        event = row.get('log_index', row.get('logIndex', row.get('traceId', row.get('index'))))
        if name == 'indexed_transactions':
            event = 'transaction'
        if event is None:
            digest = hashlib.sha256(encode(row).encode()).hexdigest()
            occurrences[digest] = occurrences.get(digest, 0) + 1
            event = 'observation:' + page_key + ':' + digest + ':' + str(occurrences[digest])
        records.append(Record(family, f'{chain}:{engine}:{tx}:{event}', row, index, tx.lower(), block))
    return records
