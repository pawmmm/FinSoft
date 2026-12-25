"""Discover Bor native transfers/fee-paying transactions by individual address.

Bor core/bor_fee_log.go fixes the emitter, token topic and five uint256 fields.
These are discovery observations; canonical transaction/receipt/block fetching
follows separately. No balances, costs or tax classifications are inferred.
"""
import re

from .domain import IngestionError, Page, Record
from .providers import hash_value, hexint

CONTRACT = '0x0000000000000000000000000000000000001010'
TRANSFER = '0xe6497e3ee548a3372136af2fcb0696db31fc6cf20260707645068bd3fe97f3c4'
FEE = '0x4dfe1bbbcf077ddc3e01291eea2d5c70c2b422b415d95645b9adcfd678cb1d63'
TOKEN_TOPIC = '0x' + CONTRACT[2:].rjust(64, '0')


def is_state_sync(transaction, receipt, block):
    """Recognize Bor's derived system receipt without inventing a chainId.

    Bor core/types/bor_receipt.go derives the hash from its literal prefix,
    uint64 big-endian block number and block hash; NewBorTransaction is empty.
    This is identity validation only, not an L1 deposit/cost association.
    """
    from Crypto.Hash import keccak
    try:
        height = hexint(block['number']); block_hash = hash_value(block['hash'])
        if not 0 <= height < 2**64:
            return False
        expected = '0x' + keccak.new(digest_bits=256,
            data=b'matic-bor-receipt-' + height.to_bytes(8, 'big') + bytes.fromhex(block_hash[2:])).hexdigest()
        zero = '0x' + '0' * 40
        members = [hash_value(v['hash'] if isinstance(v, dict) else v) for v in block['transactions']]
        return (hash_value(transaction['hash']) == hash_value(receipt['transactionHash']) == expected
            and members.count(expected) == 1 and members[-1] == expected
            and all(hexint(v['transactionIndex']) == len(members) - 1 and hexint(v['blockNumber']) == height
                and hash_value(v['blockHash']) == block_hash and v['from'].lower() == v['to'].lower() == zero
                for v in (transaction, receipt))
            and transaction.get('chainId') is None and transaction.get('input') == '0x'
            and all(hexint(transaction[k]) == 0 for k in ('nonce', 'value', 'gas', 'gasPrice', 'v', 'r', 's'))
            and hexint(receipt['status']) == 1 and hexint(receipt['gasUsed']) == 0
            and hexint(receipt.get('effectiveGasPrice', '0x0')) == 0)
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, IngestionError):
        return False


def page(source, job, stream, transport):
    start, end = job['plan']['ranges'][stream['name']]
    cursor = stream['cursor']; first = cursor.get('block', start)
    span = cursor.get('span', min(10000, end - start + 1))
    windows = [(low, min(end,low+span-1)) for low in range(first, min(end+1,first+4*span),span)]
    last = windows[-1][1]
    topic = '0x' + source['config']['address'][2:].rjust(64, '0')
    filters = [([TRANSFER, FEE], TOKEN_TOPIC, topic), (TRANSFER, TOKEN_TOPIC, None, topic)]
    records = []
    try:
        queries = [{'address':CONTRACT,'fromBlock':hex(low),'toBlock':hex(high),'topics':list(topics)}
                   for low,high in windows for topics in filters]
        for query, (values, fetch) in zip(queries, transport.rpc_logs_batch('polygon', queries)):
            topics = query['topics']; low, high = int(query['fromBlock'],16), int(query['toBlock'],16)
            if not isinstance(values, list):
                raise IngestionError('invalid_response', 'Polygon native log response is not a list.')
            if len(values) >= 10000:
                raise IngestionError('range_limit', 'The Polygon native log response reached its result cap.')
            for value in values:
                if (not isinstance(value, dict) or value.get('removed') is not False
                        or str(value.get('address', '')).lower() != CONTRACT):
                    raise IngestionError('log_filter', 'A Polygon native log is removed or outside its fixed contract scope.')
                found = value.get('topics')
                allowed = topics[0] if isinstance(topics[0], list) else [topics[0]]
                if (not isinstance(found, list) or len(found) != 4
                        or any(not isinstance(t, str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}', t) for t in found)
                        or found[0].lower() not in allowed or found[1].lower() != TOKEN_TOPIC
                        or found[len(topics)-1].lower() != topic
                        or not re.fullmatch(r'0x[0-9a-fA-F]{320}', str(value.get('data', '')))):
                    raise IngestionError('log_filter', 'A Polygon native log does not match its event, address or data filter.')
                tx, block = hash_value(value.get('transactionHash')), hash_value(value.get('blockHash'))
                height, index = hexint(value.get('blockNumber')), hexint(value.get('logIndex'))
                if not low <= height <= high:
                    raise IngestionError('log_range', 'A Polygon native log lies outside the requested block range.')
                records.append(Record('evm_log', f'137:{tx}:{index}:{block}', value, fetch, tx, height))
    except IngestionError as error:
        if error.code != 'range_limit' or span == 1:
            raise
        return Page([], {'block': first, 'span': max(1, span//2)}, checkpoint=False)
    return Page(records, {'block': last+1, 'span': span}, last == end,
                'polygon_native_event_range_only', True)
