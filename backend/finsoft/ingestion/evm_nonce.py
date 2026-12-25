"""Bounded archival nonce searches discover outgoing transactions, not wallets.

Empty current code is a prerequisite, not lifetime EOA proof. Every observed
nonce increment must match a top-level sender transaction in its containing
block. Contract CREATE nonces, EIP-7702 authorizations, resets and inconsistent
archive state must not be silently interpreted as missing payments.
"""
import re

from .domain import IngestionError, Page, Record
from .providers import hash_value, hexint

SEARCH_STEPS = 4


def nonce(value):
    result = hexint(value)
    if result >= 2**64:
        raise IngestionError('nonce_range', 'The account nonce exceeds its supported unsigned 64-bit range.')
    return result


def page(source, job, stream, transport):
    network, address = source['config']['network'], source['config']['address']
    start, end = job['plan']['ranges'][stream['name']]
    anchor = job['plan']['anchor']; chain = anchor['chain_id']
    cursor, records = dict(stream['cursor']), []

    def observe(height):
        raw, fetch = transport.rpc(network, 'eth_getTransactionCount', [address, hex(height)])
        count = nonce(raw)
        records.append(Record('evm_nonce_search', f'{chain}:{address}:{height}:{anchor["block_hash"]}',
            {'address': address, 'network': network, 'chain_id': chain, 'block_number': height,
             'outgoing_nonce': str(count), 'raw_nonce': raw, 'anchor': anchor}, fetch, block_number=height))
        return count, fetch

    def finished(fetch):
        value = {'address': address, 'network': network, 'chain_id': chain,
                 'range_start': start, 'range_end': end, 'anchor': anchor,
                 'baseline_block': cursor['baseline_block'], 'baseline_nonce': cursor['baseline_nonce'],
                 'through_nonce': cursor['through_nonce'], 'next_nonce': cursor['next_nonce'],
                 'scope': 'Observed account nonce range matched to top-level sender transactions only; incoming, internal, token, authorization and lifetime account scope remain separate'}
        records.append(Record('evm_outgoing_nonce_range',
            f'{chain}:{address}:{start}:{end}:{anchor["block_hash"]}', value, fetch, block_number=end))
        return Page(records, cursor, True, 'outgoing_nonce_range_only', True)

    if not cursor:
        code, fetch = transport.rpc(network, 'eth_getCode', [address, hex(end)])
        if not isinstance(code, str) or not re.fullmatch(r'0x(?:[0-9a-fA-F]{2})*', code):
            raise IngestionError('account_code_shape', 'The endpoint returned malformed account code.')
        if code != '0x':
            reason = 'delegated_account_nonce_scope' if code.lower().startswith('0xef0100') else 'contract_account_nonce_scope'
            records.append(Record('coverage_gap', f'nonce:{chain}:{address}:{anchor["block_hash"]}',
                {'reason': reason, 'network': network, 'address': address, 'anchor': anchor,
                 'message': 'Contract/delegated account nonces do not establish outgoing transaction history.'},
                fetch, block_number=end))
            return Page(records, {}, True, 'outgoing_nonce_contract_scope_unavailable', False)
        baseline_block = max(0, start - 1)
        baseline, _ = observe(baseline_block)
        through, fetch = observe(end)
        if baseline > through:
            raise IngestionError('nonce_order', 'Account nonces decreased across the requested range. No outgoing coverage was inferred.')
        cursor = {'phase': 'search', 'baseline_block': baseline_block, 'baseline_nonce': str(baseline),
                  'next_nonce': str(baseline), 'through_nonce': str(through),
                  'low': baseline_block, 'high': end, 'low_nonce': str(baseline), 'high_nonce': str(through)}
        if baseline == through:
            return finished(fetch)

    target, through = int(cursor['next_nonce']), int(cursor['through_nonce'])
    if cursor['phase'] == 'search':
        for _ in range(SEARCH_STEPS):
            if cursor['high'] - cursor['low'] <= 1:
                cursor['phase'] = 'boundary'
                break
            mid = (cursor['low'] + cursor['high']) // 2
            count, _ = observe(mid)
            if not int(cursor['low_nonce']) <= count <= int(cursor['high_nonce']):
                raise IngestionError('nonce_order', 'Historical account nonces contradict the saved search bounds.')
            if count <= target:
                cursor.update(low=mid, low_nonce=str(count))
            else:
                cursor.update(high=mid, high_nonce=str(count))
        if cursor['high'] - cursor['low'] <= 1:
            cursor['phase'] = 'boundary'
        # Save the search before requesting a full block or execution proof.
        return Page(records, cursor, checkpoint=False)

    height = cursor['high']
    before, _ = observe(height - 1)
    after, final_fetch = observe(height)
    if (before != target or before != int(cursor['low_nonce'])
            or after != int(cursor['high_nonce']) or not target < after <= through):
        raise IngestionError('nonce_boundary', 'The historical nonce boundary changed or is inconsistent. Its cursor was not advanced.')
    block, fetch = transport.rpc(network, 'eth_getBlockByNumber', [hex(height), True])
    if (not isinstance(block, dict) or hexint(block.get('number')) != height
            or not isinstance(block.get('transactions'), list)):
        raise IngestionError('nonce_block', 'The nonce boundary did not return its full containing block.')
    block_hash = hash_value(block.get('hash')); hexint(block.get('timestamp'))
    candidates, identities = [], set()
    for index, tx in enumerate(block['transactions']):
        if not isinstance(tx, dict):
            raise IngestionError('nonce_block', 'The nonce boundary omitted full transaction objects.')
        tx_hash = hash_value(tx.get('hash'))
        if tx_hash in identities:
            raise IngestionError('nonce_block', 'The containing block repeated a transaction identity.')
        identities.add(tx_hash)
        if str(tx.get('from', '')).lower() != address:
            continue
        if (hash_value(tx.get('blockHash')) != block_hash or hexint(tx.get('blockNumber')) != height
                or hexint(tx.get('transactionIndex')) != index
                or tx.get('chainId') is not None and hexint(tx['chainId']) != chain):
            raise IngestionError('nonce_block', 'An outgoing candidate does not match its containing block or chain.')
        candidates.append((nonce(tx.get('nonce')), tx_hash))
    if (len(candidates) != after - before
            or any(count != before + index for index, (count, _) in enumerate(candidates))):
        raise IngestionError('nonce_sender_gap', 'Account nonce increments do not match top-level sender transactions. Contract or authorization history requires separate evidence.')
    records.append(Record('evm_nonce_search_block', f'{chain}:{address}:{block_hash}', block, fetch, block_number=height))
    for count, tx_hash in candidates:
        records.append(Record('evm_transaction_reference', f'{chain}:{tx_hash}',
            {'source_id': source['id'], 'network': network, 'address': address, 'tx_hash': tx_hash,
             'origin': 'archival_sender_nonce_boundary', 'nonce': str(count), 'block_number': height,
             'block_hash': block_hash}, fetch, tx_hash, height))
    cursor.update(phase='search', next_nonce=str(after), low=height, high=end,
                  low_nonce=str(after), high_nonce=str(through))
    if after == through:
        return finished(final_fetch)
    return Page(records, cursor, checkpoint=False)
