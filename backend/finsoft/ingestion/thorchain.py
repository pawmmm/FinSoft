"""Public THORChain mainnet evidence across explicit chain eras.

Address indexes and protocol summaries remain distinct. Native transactions need
their encoded hash, containing block and matching block execution result. These
records do not establish complete all-era history or financial/tax treatment.
"""
import base64
import hashlib
import json
import re

from ..cosmos_wire import decode_query
from ..protobuf_wire import encode_bytes, encode_text, encode_uint
from .cosmos import block_hash, integer
from .domain import IngestionError, Page, Record, encode


ERAS = {
    'thorchain-mainnet-v1': {'service': 'thorchain:rpc-v1', 'start': 4786560, 'end': 17562000, 'stream': 'native_v1'},
    'thorchain-1': {'service': 'thorchain:rpc-current', 'start': 17562001, 'end': None, 'stream': 'native_current'},
}
SEARCH_KEYS = ('message.sender', 'transfer.sender', 'transfer.recipient')
PAGE_SIZE = 50
HASH = re.compile(r'[A-Fa-f0-9]{64}')
BANK_QUERY = '/cosmos.bank.v1beta1.Query/AllBalances'


def rpc(transport, era, method, parameters=None):
    value, index = transport.public(ERAS[era]['service'], '/' + method, parameters or {})
    if (not isinstance(value, dict) or value.get('jsonrpc') != '2.0' or value.get('error')
            or not isinstance(value.get('result'), dict)):
        raise IngestionError('thorchain_rpc_unavailable', 'The selected THORChain era did not return this public read. Retain its response and review archive coverage.')
    return value['result'], index


def block(transport, era, height, expected=None):
    value, index = rpc(transport, era, 'block', {'height': str(height)})
    header = value.get('block', {}).get('header', {})
    digest = block_hash(value)
    if (header.get('chain_id') != era or integer(header.get('height')) != height
            or not isinstance(digest, str) or not HASH.fullmatch(digest) or not isinstance(header.get('time'), str)):
        raise IngestionError('wrong_network', 'The THORChain block does not confirm its mainnet era and height.')
    if expected and digest.upper() != expected.upper():
        raise IngestionError('reorg', 'A pinned THORChain block changed. Retain this job for review.')
    return value, index


def transaction_identity(tx):
    digest = tx.get('hash') if isinstance(tx, dict) else None
    if not isinstance(digest, str) or not HASH.fullmatch(digest):
        raise IngestionError('record_identity', 'A THORChain transaction needs its complete native hash.')
    try:
        raw = base64.b64decode(tx['tx'], validate=True)
    except (KeyError, TypeError, ValueError):
        raise IngestionError('record_identity', 'The THORChain transaction omitted valid encoded bytes.') from None
    if hashlib.sha256(raw).hexdigest().upper() != digest.upper():
        raise IngestionError('record_identity', 'The encoded THORChain transaction hash disagrees.')
    return digest.upper(), integer(tx.get('height')), integer(tx.get('index'))


class ThorchainAdapter:
    def __init__(self, repository=None):
        self.repository = repository

    def prepare(self, source, plan, transport):
        epochs, ranges = {}, {}
        for era in source['config']['eras']:
            spec = ERAS[era]
            status, _ = rpc(transport, era, 'status')
            node, sync = status.get('node_info', {}), status.get('sync_info', {})
            if (node.get('network') != era or node.get('other', {}).get('tx_index') != 'on'
                    or type(sync.get('catching_up')) is not bool or era == 'thorchain-1' and sync['catching_up']):
                raise IngestionError('wrong_network', 'The THORChain node must confirm its selected mainnet era and enabled transaction index.')
            latest = integer(sync.get('latest_block_height'))
            tip = min(latest, spec['end']) if spec['end'] is not None else latest-source['config']['confirmation_lag']
            earliest = integer(sync.get('earliest_block_height'))
            if tip < spec['start'] or earliest < spec['start'] or earliest > latest:
                raise IngestionError('invalid_response', 'The THORChain node returned inconsistent era or retained block bounds.')
            containing, _ = block(transport, era, tip)
            stream = spec['stream']
            start = max(spec['start'], source['config']['from_height'], plan.get('ranges', {}).get(stream, [0])[0])
            if start > tip:
                raise IngestionError('range_future', 'The THORChain history starts after this era anchor.')
            epochs[era] = {'chain_id': era, 'block_number': tip, 'block_hash': block_hash(containing).upper(),
                'timestamp': containing['block']['header']['time'], 'retained_block_start': earliest,
                'node_tip': latest, 'retired_catching_up_flag': sync['catching_up'], 'tx_index': 'on'}
            ranges[stream] = [start, tip]
        if 'thorchain-1' in epochs:
            height = epochs['thorchain-1']['block_number']; ranges['state'] = [height, height]
        else:
            ranges['state'] = [None, None]
        ranges.update({'protocol': [None, None], 'scope': [None, None]})
        for old in plan.get('previous_anchors', []):
            for era, anchor in old.get('epochs', {}).items():
                if era not in epochs:
                    raise IngestionError('wrong_network', 'A previous THORChain checkpoint uses an unselected mainnet era.')
                block(transport, era, anchor['block_number'], anchor['block_hash'])
        return {**plan, 'prepared': True, 'ranges': ranges, 'anchor': {'network': 'thorchain', 'epochs': epochs},
            'native_scope': 'Provider address indexes in explicit eras; legacy era, genesis transitions and unindexed protocol activity remain separate.'}

    def check_anchor(self, source, plan, transport):
        for era, anchor in plan['anchor']['epochs'].items():
            block(transport, era, anchor['block_number'], anchor['block_hash'])

    def page(self, source, job, stream, transport, unused=None):
        name = stream['name']
        if name.startswith('native_'):
            era = next((key for key, spec in ERAS.items() if spec['stream'] == name), None)
            if era not in job['plan']['anchor']['epochs']:
                raise IngestionError('wrong_network', 'The native THORChain stream has no selected era anchor.')
            return self.native_page(source, job, stream, transport, era)
        if name == 'state':
            return self.state_page(source, job, stream, transport)
        if name == 'protocol':
            return self.protocol_page(source, job, stream, transport)
        if name != 'scope':
            raise ValueError('Unsupported THORChain stream')
        era, anchor = next(iter(job['plan']['anchor']['epochs'].items()))
        _, index = block(transport, era, anchor['block_number'], anchor['block_hash'])
        value = {'address': source['config']['address'], 'anchor': job['plan']['anchor'],
            'search_keys': list(SEARCH_KEYS), 'reason': 'thorchain_explicit_era_and_index_limits',
            'legacy_era': {'chain_id': 'thorchain', 'range': [0, 4786559], 'status': 'archive_endpoint_not_configured'},
            'limitations': ['A pruned node empty index does not prove historical absence.',
                'Address-index retention is not proven by block availability alone.',
                'Protocol summaries and bank/state events overlap and cannot all be posted.',
                'Sender-paid fees, asset units, original costs and ownership require separate native decoding and ledger review.']}
        return Page([Record('thorchain_scope', 'scope:' + hashlib.sha256(encode(value).encode()).hexdigest(), value, index)], {}, True,
                    'thorchain_era_index_scope_only', False)

    def native_page(self, source, job, stream, transport, era):
        cursor = stream['cursor']; key = cursor.get('key_index', 0); page = cursor.get('page', 1)
        if type(key) is not int or not 0 <= key < len(SEARCH_KEYS) or type(page) is not int or page < 1:
            raise IngestionError('pagination_shape', 'Invalid saved THORChain native cursor.')
        address = source['config']['address']; anchor = job['plan']['anchor']['epochs'][era]
        start, end = job['plan']['ranges'][stream['name']]
        # Retired indexes are immutable. Avoid expensive compound height scans;
        # validate each returned era/height and filter the requested lower bound.
        query = f"{SEARCH_KEYS[key]}='{address}'"
        if era == 'thorchain-1':
            query += f' AND tx.height<={end}'
        value, index = rpc(transport, era, 'tx_search', {'query': json.dumps(query), 'page': str(page),
            'per_page': str(PAGE_SIZE), 'order_by': json.dumps('asc'), 'prove': 'true'})
        total = integer(value.get('total_count')); rows = value.get('txs') or []
        if cursor.get('total') is not None and total != cursor['total']:
            raise IngestionError('pagination_changed', 'The pinned THORChain address index count changed. No cursor was advanced.')
        if not isinstance(rows, list) or len(rows) != min(PAGE_SIZE, max(0, total-(page-1)*PAGE_SIZE)):
            raise IngestionError('pagination_shape', 'The THORChain index omitted or repeated a page.')
        records, seen = [], set(cursor.get('seen', [])); last = tuple(cursor.get('last', [-1, -1])); cached = {}
        for tx in rows:
            digest, height, position = transaction_identity(tx)
            spec = ERAS[era]
            if (height < spec['start'] or height > end or position < 0 or (height, position) <= last or digest in seen):
                raise IngestionError('pagination_stalled', 'A THORChain index repeated/reordered a transaction or crossed its era anchor.')
            seen.add(digest); last = (height, position)
            if height < start:
                continue
            if height not in cached:
                containing, block_index = block(transport, era, height, anchor['block_hash'] if height == end else None)
                execution, execution_index = rpc(transport, era, 'block_results', {'height': str(height)})
                txs = containing.get('block', {}).get('data', {}).get('txs') or []
                result_rows = execution.get('txs_results') or []
                if integer(execution.get('height')) != height or not isinstance(result_rows, list) or len(result_rows) != len(txs):
                    raise IngestionError('record_identity', 'THORChain block execution does not align with its original transaction positions.')
                cached[height] = containing, execution, block_index, execution_index
            containing, execution, block_index, execution_index = cached[height]
            txs = containing['block'].get('data', {}).get('txs') or []
            if position >= len(txs) or txs[position] != tx['tx']:
                raise IngestionError('record_identity', 'The original THORChain block did not confirm the indexed bytes and position.')
            actual = execution['txs_results'][position]; indexed = tx.get('tx_result')
            if not isinstance(indexed, dict) or any(actual.get(k) != indexed.get(k) for k in ('code', 'events', 'log', 'data')):
                raise IngestionError('record_identity', 'The THORChain index and independent block execution result disagree.')
            identity = era + ':' + digest
            records.extend([
                Record('thorchain_transaction', identity, {'chain_id': era, 'network': 'thorchain', 'transaction': tx,
                    'block_hash': block_hash(containing).upper(), 'timestamp': containing['block']['header']['time'],
                    'verification': 'encoded_tx_sha256_and_containing_block_position'}, index, digest, height),
                Record('thorchain_execution', identity, {'chain_id': era, 'tx_hash': digest, 'height': height,
                    'index': position, 'block_hash': block_hash(containing).upper(), 'execution': actual}, execution_index, digest, height)])
        for height, (containing, _, block_index, _) in cached.items():
            records.append(Record('thorchain_block', era + ':' + str(height), containing, block_index, block_number=height))
        scope = {'chain_id': era, 'address': address, 'search_key': SEARCH_KEYS[key], 'total_indexed_rows': total,
                 'requested_range': [start, end], 'anchor': anchor, 'search_is_address_index_only': True}
        records.append(Record('thorchain_search_scope', era + ':' + address + ':' + SEARCH_KEYS[key] + ':' + str(end), scope, index))
        more = page*PAGE_SIZE < total
        following = ({'key_index': key, 'page': page+1, 'total': total, 'seen': sorted(seen), 'last': list(last)} if more
                     else {'key_index': key+1, 'page': 1})
        return Page(records, following, not more and key+1 == len(SEARCH_KEYS), 'thorchain_address_index_only', False)

    def state_page(self, source, job, stream, transport):
        anchor = job['plan']['anchor']['epochs'].get('thorchain-1')
        if anchor is None:
            return Page([], {}, True, 'thorchain_current_state_unselected', False)
        cursor = stream['cursor']; key = cursor.get('next_key', '')
        try:
            raw_key = base64.b64decode(key, validate=True)
        except (ValueError, TypeError):
            raise IngestionError('pagination_shape', 'Invalid saved THORChain bank-state page key.') from None
        request = encode_text(1, source['config']['address']) + encode_bytes(2,
            (encode_bytes(1, raw_key) if raw_key else b'') + encode_uint(3, 100))
        value, index = rpc(transport, 'thorchain-1', 'abci_query', {'path': json.dumps(BANK_QUERY),
            'data': '0x' + request.hex(), 'height': str(anchor['block_number']), 'prove': 'false'})
        response = value.get('response', {})
        if str(response.get('code', 0)) != '0' or integer(response.get('height')) != anchor['block_number']:
            raise IngestionError('state_unavailable', 'The THORChain node did not confirm bank state at the pinned height.')
        try:
            decoded = decode_query('AllBalances', response['value'])
        except (KeyError, TypeError, ValueError):
            raise IngestionError('invalid_response', 'The pinned THORChain bank response is malformed.') from None
        next_key = decoded['next_key']; seen = cursor.get('seen_keys', [])
        if next_key and (next_key == key or next_key in seen):
            raise IngestionError('pagination_stalled', 'The THORChain bank-state page key repeated.')
        observation = {'network': 'thorchain', 'chain_id': 'thorchain-1', 'address': source['config']['address'],
            'block_number': anchor['block_number'], 'block_hash': anchor['block_hash'], 'timestamp': anchor['timestamp'],
            'rows': decoded['rows'], 'page_key': key, 'next_key': next_key, 'state_scope': 'Pinned bank denominations only; other custody and protocol state remain separate.'}
        return Page([Record('thorchain_bank_state', 'thorchain-1:' + str(anchor['block_number']) + ':' + key, observation, index,
                            block_number=anchor['block_number'])],
            {'next_key': next_key, 'seen_keys': seen+[key]}, not next_key, 'thorchain_pinned_bank_state_only', False)

    def protocol_page(self, source, job, stream, transport):
        offset = stream['cursor'].get('offset', 0)
        value, index = transport.public('thorchain:midgard', '/v2/actions',
            {'address': source['config']['address'], 'limit': PAGE_SIZE, 'offset': offset})
        if not isinstance(value, dict):
            raise IngestionError('invalid_response', 'Midgard omitted its protocol action envelope.')
        total = integer(value.get('count')); rows = value.get('actions')
        if stream['cursor'].get('total') is not None and total != stream['cursor']['total']:
            raise IngestionError('pagination_changed', 'The Midgard action count changed during pagination. Retain this capture for review.')
        if not isinstance(rows, list) or len(rows) != min(PAGE_SIZE, max(0, total-offset)):
            raise IngestionError('pagination_shape', 'Midgard omitted or repeated a protocol action page.')
        records = []
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get('in'), list) or not isinstance(row.get('out'), list)
                    or not isinstance(row.get('type'), str) or not isinstance(row.get('status'), str)):
                raise IngestionError('record_identity', 'Malformed Midgard protocol action identity.')
            integer(row.get('height')); integer(row.get('date'))
            identity = hashlib.sha256(encode({'height': row['height'], 'type': row['type'], 'in': row['in'], 'out': row['out']}).encode()).hexdigest()
            records.append(Record('thorchain_protocol_action', identity, {'network': 'thorchain', 'address': source['config']['address'],
                'action': row, 'scope': 'Protocol index observation; normalized amounts and fees are not native chain quantities or independent executions.'}, index))
        return Page(records, {'offset': offset+len(rows), 'total': total}, offset+len(rows) >= total,
                    'thorchain_protocol_index_only', False)
