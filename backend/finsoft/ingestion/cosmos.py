"""Read-only Cosmos Hub epoch archives with transaction/block verification.

Search results are discovery evidence, not a certificate of every protocol's
address index coverage. Staking/genesis state and economic decoding stay separate.
"""
import base64
import hashlib
import json
import re

from .domain import IngestionError, Page, Record

HASH = re.compile(r'[0-9A-Fa-f]{64}')
SEARCH_KEYS = ('message.sender', 'transfer.sender', 'transfer.recipient',
               'coin_spent.spender', 'coin_received.receiver', 'sender', 'recipient')
PAGE_SIZE = 50
WINDOWS = {'cosmoshub-4': 10_000}      # the live epoch's archive searches at most this many blocks at a time


def integer(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]+', value):
        return int(value)
    raise IngestionError('invalid_response', 'The Cosmos archive omitted an exact non-negative integer.')


def result(transport, chain, path, parameters=None):
    value, fetch = transport.public('cosmos:' + chain, path, parameters)
    if not isinstance(value, dict) or value.get('error') or not isinstance(value.get('result'), dict):
        raise IngestionError('rpc_rejected', 'The Cosmos archive rejected this indexed read. Its history range remains incomplete.')
    return value['result'], fetch


def block_hash(value):
    # Tendermint 0.30--0.32 wrapped this inside BlockMeta. Preserve
    # that original response rather than rewriting archived payloads.
    identifiers = [candidate.get('hash') for candidate in
        (value.get('block_id', {}), value.get('block_meta', {}).get('block_id', {})) if candidate]
    if not identifiers or len(set(identifiers)) != 1:
        raise IngestionError('record_identity', 'The Cosmos block identifier is missing or conflicting.')
    return identifiers[0]


def block(transport, chain, height, expected_hash=None):
    value, fetch = result(transport, chain, '/block', {'height': str(height)})
    header = value.get('block', {}).get('header', {})
    digest = block_hash(value)
    if (header.get('chain_id') != chain or integer(header.get('height')) != height
            or not isinstance(digest, str) or not HASH.fullmatch(digest)
            or not isinstance(header.get('time'), str)):
        raise IngestionError('wrong_network', 'The Cosmos block does not confirm its requested mainnet epoch and height.')
    if expected_hash and digest.upper() != expected_hash.upper():
        raise IngestionError('reorg', 'The pinned Cosmos block changed. Review a fresh history job.')
    return value, fetch


class CosmosAdapter:
    def __init__(self, repository):
        self.repository = repository

    def prepare(self, source, plan, transport):
        chain = source['config']['chain_id']
        status, _ = result(transport, chain, '/status')
        sync, node = status.get('sync_info', {}), status.get('node_info', {})
        # Retired epochs cannot catch up to a live peer network. Their archive
        # tips are pinned and rechecked just like every returned block; require
        # a fully synchronized node for the current epoch only.
        if (node.get('network') != chain or type(sync.get('catching_up')) is not bool
                or chain == 'cosmoshub-4' and sync['catching_up']
                or node.get('other', {}).get('tx_index') != 'on'):
            raise IngestionError('wrong_network', 'The Cosmos archive must serve the selected mainnet epoch with transaction indexing enabled.')
        tip, tip_hash = integer(sync.get('latest_block_height')), sync.get('latest_block_hash')
        if tip < 1 or not isinstance(tip_hash, str) or not HASH.fullmatch(tip_hash):
            raise IngestionError('invalid_response', 'The Cosmos archive omitted a valid indexed chain tip.')
        block(transport, chain, tip, tip_hash)
        for previous in plan.get('previous_anchors', []):
            if previous.get('chain_id') != chain:
                raise IngestionError('wrong_network', 'A Cosmos checkpoint belongs to another mainnet epoch.')
            block(transport, chain, previous['block_number'], previous['block_hash'])
        start = plan['ranges']['transactions'][0]
        if start > tip:
            raise IngestionError('range_future', 'The Cosmos history starts after the archive tip.')
        return {**plan, 'prepared': True, 'ranges': {'transactions': [start, tip], 'scope': [None, None]},
                'anchor': {'network': 'cosmos', 'chain_id': chain, 'block_number': tip, 'block_hash': tip_hash.upper(),
                           'archive_catching_up_flag': sync['catching_up'],
                           'provider': 'Citizen Web3 public mainnet epoch archive'}}

    def page(self, source, job, stream, transport, unused=None):
        chain, address = source['config']['chain_id'], source['config']['address']
        anchor = job['plan']['anchor']
        if stream['name'] == 'scope':
            value = {'reason': 'cosmos_indexed_transaction_scope', 'network': 'cosmos', 'chain_id': chain,
                     'search_keys': list(SEARCH_KEYS), 'address': address, 'anchor': anchor,
                     'limitations': ['Address searches may omit unindexed protocol activity.',
                                     'Genesis migrations, staking rewards, slashes and bank/staked state require independent verification.',
                                     'Raw encoded transactions and ABCI results require economic decoding outside ingestion.']}
            _, fetch = block(transport, chain, anchor['block_number'], anchor['block_hash'])
            return Page([Record('coverage_gap', chain + ':indexed_scope', value, fetch)], {}, True,
                        'indexed_history_genesis_staking_and_state_pending', False)
        start, end = job['plan']['ranges']['transactions']
        cursor = stream['cursor'] if 'low' in stream['cursor'] else {}      # saved before windows: read again from the start
        key_index, page, low = cursor.get('key_index', 0), cursor.get('page', 1), cursor.get('low', max(1, start))
        high = min(end, low + WINDOWS.get(chain, end) - 1)
        query = f"{SEARCH_KEYS[key_index]}='{address}' AND tx.height>={low} AND tx.height<={high}"
        value, fetch = result(transport, chain, '/tx_search',
            {'query': json.dumps(query), 'prove': 'false', 'page': str(page),
             'per_page': str(PAGE_SIZE), 'order_by': json.dumps('asc')})
        total, rows = integer(value.get('total_count')), value.get('txs')
        if rows is None:
            rows = []
        if cursor.get('total') is not None and total != cursor['total']:
            raise IngestionError('pagination_changed', 'The count of the pinned Cosmos search changed between pages.')
        if not isinstance(rows, list) or len(rows) != min(PAGE_SIZE, max(0, total - (page-1)*PAGE_SIZE)):
            raise IngestionError('pagination_shape', 'The Cosmos archive returned an incomplete or inconsistent search page.')
        records, seen, last = [], list(cursor.get('seen', [])), tuple(cursor.get('last', [-1, -1]))
        blocks = {}
        for tx in rows:
            tx_hash = tx.get('hash') if isinstance(tx, dict) else None
            if not isinstance(tx_hash, str) or not HASH.fullmatch(tx_hash):
                raise IngestionError('record_identity', 'A Cosmos search result omitted its transaction hash.')
            tx_hash = tx_hash.upper(); height, index = integer(tx.get('height')), integer(tx.get('index'))
            if not low <= height <= high or (height, index) <= last or tx_hash in seen:
                raise IngestionError('pagination_stalled', 'The Cosmos archive repeated or reordered transactions outside the pinned query.')
            try:
                raw = base64.b64decode(tx['tx'], validate=True)
            except (KeyError, ValueError, TypeError):
                raise IngestionError('record_identity', 'A Cosmos transaction omitted valid encoded bytes.') from None
            if hashlib.sha256(raw).hexdigest().upper() != tx_hash:
                raise IngestionError('record_identity', 'Cosmos transaction bytes do not match their hash.')
            if height not in blocks:
                blocks[height] = block(transport, chain, height, anchor['block_hash'] if height == end else None)
            containing, block_fetch = blocks[height]
            encoded_txs = containing.get('block', {}).get('data', {}).get('txs') or []
            if not isinstance(encoded_txs, list) or index >= len(encoded_txs) or encoded_txs[index] != tx['tx']:
                raise IngestionError('record_identity', 'The Cosmos containing block does not confirm the indexed transaction.')
            if not isinstance(tx.get('tx_result'), dict):
                raise IngestionError('record_identity', 'The Cosmos transaction execution result is missing.')
            identity = chain + ':' + tx_hash
            records.append(Record('cosmos_transaction', identity,
                {'network': 'cosmos', 'chain_id': chain, 'transaction': tx,
                 'block_hash': block_hash(containing), 'timestamp': containing['block']['header']['time'],
                 'verification': 'encoded_tx_sha256_and_containing_block_membership'}, fetch, tx_hash, height))
            seen.append(tx_hash); last = (height, index)
        for height, (containing, block_fetch) in blocks.items():
            records.append(Record('cosmos_block', chain + ':' + str(height), containing, block_fetch, block_number=height))
        block(transport, chain, anchor['block_number'], anchor['block_hash'])
        more = page * PAGE_SIZE < total
        if more:
            following = {'key_index': key_index, 'page': page+1, 'low': low, 'total': total, 'seen': seen, 'last': list(last)}
        elif key_index+1 < len(SEARCH_KEYS):
            following = {'key_index': key_index+1, 'page': 1, 'low': low}
        else:                                                  # every search of this window is read: the next one
            following = {'key_index': 0, 'page': 1, 'low': high+1}
        return Page(records, following, following['low'] > end)
