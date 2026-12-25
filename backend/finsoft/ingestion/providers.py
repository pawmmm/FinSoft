"""Provider-specific pagination and identities; never post financial activity."""
import hashlib
import re
import time

from .domain import IngestionError, NETWORKS, Page, Record, encode

TRANSFER = '0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'


def hexint(value):
    if not isinstance(value, str) or not re.fullmatch(r'0x[0-9a-fA-F]+', value):
        raise IngestionError('invalid_response', 'Provider returned an invalid hexadecimal integer.')
    return int(value, 16)


def hash_value(value):
    if not isinstance(value, str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}', value):
        raise IngestionError('invalid_response', 'Provider returned an invalid transaction or block hash.')
    return value.lower()


class InfuraAdapter:
    def __init__(self, repository=None):
        self.repository = repository

    @staticmethod
    def saved_block(transport, network, number):
        """A block pinned earlier. ``null`` means the node that answered does not have it (a gateway's nodes are not
        all equally far, and finality can come from another host): asked again, then held as temporary. Only a
        block with another hash is a changed chain."""
        for attempt in range(3):
            block, _ = transport.rpc(network, 'eth_getBlockByNumber', [hex(number), False])
            if block is not None:
                return block
            if attempt < 2:
                time.sleep(2 ** attempt if transport.http_transport is None else 0)
        raise IngestionError('provider_busy', 'The provider does not have the pinned block yet. The saved page remains unchanged.', True)

    def check_anchor(self, source, plan, transport):
        anchor = plan['anchor']
        current = self.saved_block(transport, source['config']['network'], anchor['block_number'])
        if not isinstance(current, dict) or hash_value(current.get('hash')) != anchor['block_hash']:
            raise IngestionError('reorg', 'The pinned block changed. Coverage is held for review; cancel this job and backfill again.')

    def prepare(self, source, plan, transport):
        config, network = source['config'], source['config']['network']
        if 'token_wallets' in plan:
            from .evm_token_history import event_profile
            event_profile(plan)
        chain, _ = transport.rpc(network, 'eth_chainId', [])
        if hexint(chain) != NETWORKS[network]['chain_id']:
            raise IngestionError('wrong_network', 'Infura returned a different chain ID. No wallet history was imported.')
        if expected := NETWORKS[network].get('genesis_hash'):
            genesis, _ = transport.rpc(network, 'eth_getBlockByNumber', ['0x0', False])
            if (not isinstance(genesis, dict) or hexint(genesis.get('number')) != 0
                    or hash_value(genesis.get('hash')) != expected):
                raise IngestionError('wrong_network', 'The RPC mainnet genesis block did not match the configured network.')
        for old in plan.get('previous_anchors', []):
            block = self.saved_block(transport, network, old['block_number'])
            if not isinstance(block, dict) or hash_value(block.get('hash')) != old['block_hash']:
                raise IngestionError('reorg', 'A saved block changed. Coverage is held for review; cancel this job and backfill again.')
        block, _ = transport.rpc(network, 'eth_getBlockByNumber', ['finalized', False])
        if not isinstance(block, dict):
            raise IngestionError('finality_unavailable', 'This endpoint did not provide a finalized block. No latest-block fallback was used.')
        height, block_hash = hexint(block.get('number')), hash_value(block.get('hash'))
        if height < config['from_block']:
            raise IngestionError('range_future', 'The start block is later than the finalized chain height.')
        ranges = {key: [start, height] for key, (start, _) in plan['ranges'].items()}
        for state in ('state', 'token_state'):
            if state in ranges:
                ranges[state] = [height, height]
        token_plan = ({'token_contracts': self.repository.token_contract_candidates(source['id'], height),
                       'token_scope': 'Frozen known Transfer-contract candidates only; no full-wallet or historical-scale claim'}
                      if 'token_state' in ranges else {})
        return {**plan, **token_plan, 'prepared': True, 'ranges': ranges,
                'anchor': {'chain_id': NETWORKS[network]['chain_id'], 'block_number': height, 'block_hash': block_hash,
                           **({'token_scope_sha256': plan['token_scope_sha256']} if 'token_scope_sha256' in plan else {}),
                           **({'token_event_profile': plan['token_event_profile']} if 'token_event_profile' in plan else {})}}

    def page(self, source, job, stream, transport, receipt_hashes=None):
        config, plan, cursor = source['config'], job['plan'], stream['cursor']
        network, address = config['network'], config['address']
        name = stream['name']
        start, end = plan['ranges'][name]
        anchor = plan['anchor']
        if 'token_wallets' in plan:
            from .evm_token_history import event_profile
            event_profile(plan)
        self.check_anchor(source, plan, transport)
        chain = anchor['chain_id']
        if name == 'token_state':
            from .evm_tokens import page
            return page(source, job, stream, transport)
        if name == 'token_history':
            from .evm_token_history import page
            return page(source, job, stream, transport)
        if name == 'rpc_transactions':
            from .evm_verification import transaction_page
            return transaction_page(source, job, stream, transport, receipt_hashes or [])
        if name == 'rpc_calls':
            from .evm_verification import execution_page
            return execution_page(source, job, stream, transport, receipt_hashes or [], self.repository)
        if name == 'polygon_native_logs':
            from .polygon_native import page
            return page(source, job, stream, transport)
        if name == 'nonce_transactions':
            from .evm_nonce import page
            return page(source, job, stream, transport)
        if name.startswith('indexed_'):
            from .evm_index import indexed_page
            return indexed_page(source, job, stream, transport)
        if name == 'state':
            balance, index = transport.rpc(network, 'eth_getBalance', [address, hex(end)])
            nonce, nonce_index = transport.rpc(network, 'eth_getTransactionCount', [address, hex(end)])
            hexint(balance); hexint(nonce)
            key = f'{chain}:{address}:{anchor["block_hash"]}'
            return Page([
                Record('evm_balance', key, {'balance_wei': str(hexint(balance)), 'raw_balance': balance,
                       'address': address, **anchor}, index, block_number=end),
                Record('evm_nonce', key, {'outgoing_nonce': str(hexint(nonce)), 'raw_nonce': nonce,
                       'address': address, **anchor}, nonce_index, block_number=end)], {'block': end}, True)
        if name == 'receipts':
            records, after = [], cursor.get('after', '')
            for tx_hash in receipt_hashes or []:
                value, index = transport.rpc(network, 'eth_getTransactionReceipt', [tx_hash])
                if not isinstance(value, dict) or hash_value(value.get('transactionHash')) != tx_hash:
                    raise IngestionError('receipt_missing', 'A discovered transaction has no matching receipt. Coverage remains incomplete.')
                height = hexint(value.get('blockNumber'))
                if not start <= height <= end:
                    raise IngestionError('receipt_range', 'A transaction receipt moved outside the pinned range.')
                hash_value(value.get('blockHash'))
                records.append(Record('evm_receipt', f'{chain}:{tx_hash}', value, index, tx_hash, height))
                after = tx_hash
            return Page(records, {'after': after}, not receipt_hashes)
        first = cursor.get('block', start)
        if name == 'blocks':
            value, index = transport.rpc(network, 'eth_getBlockByNumber', [hex(first), True])
            if not isinstance(value, dict) or hexint(value.get('number')) != first or not isinstance(value.get('transactions'), list):
                raise IngestionError('block_missing', 'A requested block is missing or incomplete.')
            block_hash = hash_value(value.get('hash'))
            records = []
            for tx in value['transactions']:
                if not isinstance(tx, dict):
                    raise IngestionError('invalid_response', 'The endpoint returned transaction hashes instead of full blocks.')
                if address not in (str(tx.get('from', '')).lower(), str(tx.get('to', '')).lower()):
                    continue
                tx_hash = hash_value(tx.get('hash'))
                if hash_value(tx.get('blockHash')) != block_hash:
                    raise IngestionError('block_mismatch', 'A transaction does not match its containing block.')
                records.append(Record('evm_transaction', f'{chain}:{tx_hash}', tx, index, tx_hash, first))
            return Page(records, {'block': first + 1}, first == end)
        if name == 'traces':
            last = min(end, first + 99)
            direction, offset = cursor.get('direction', 'fromAddress'), cursor.get('offset', 0)
            parameters = {'fromBlock': hex(first), 'toBlock': hex(last), direction: [address], 'after': offset, 'count': 1000}
            values, index = transport.rpc(network, 'trace_filter', [parameters])
            if not isinstance(values, list):
                raise IngestionError('invalid_response', 'Trace response is not a list.')
            records = []
            for row in values:
                if not isinstance(row, dict) or not isinstance(row.get('traceAddress'), list):
                    raise IngestionError('invalid_response', 'A trace is missing its stable identity.')
                tx_hash = hash_value(row.get('transactionHash'))
                height = row.get('blockNumber')
                height = hexint(height) if isinstance(height, str) else height
                if not isinstance(height, int) or not first <= height <= last:
                    raise IngestionError('trace_range', 'A trace does not belong to the requested range.')
                hash_value(row.get('blockHash'))
                identity = f'{chain}:{tx_hash}:' + encode(row['traceAddress'])
                records.append(Record('evm_trace', identity, row, index, tx_hash, height))
            signature = hashlib.sha256(encode(values).encode()).hexdigest()
            if values and offset and signature == cursor.get('page_signature'):
                raise IngestionError('pagination_stalled', 'Infura repeated a trace page. No cursor was advanced.')
            # Some servers cap count below the requested value. Only an explicit
            # empty continuation proves this direction is exhausted.
            more = bool(values)
            if more:
                following = {'block': first, 'direction': direction, 'offset': offset + len(values), 'page_signature': signature}
            elif direction == 'fromAddress':
                following = {'block': first, 'direction': 'toAddress', 'offset': 0}
            else:
                following = {'block': last + 1, 'direction': 'fromAddress', 'offset': 0}
            return Page(records, following, not more and direction == 'toAddress' and last == end)
        # ERC-20 and ERC-721 share the Transfer signature. Keep contracts/log bytes;
        # symbol, ownership and token type are not inferred here.
        span = cursor.get('span', 5000)
        last = min(end, first + span - 1)
        topic = '0x' + address[2:].rjust(64, '0')
        records = []
        try:
            for topics in ([TRANSFER, topic], [TRANSFER, None, topic]):
                values, index = transport.rpc(network, 'eth_getLogs', [{'fromBlock': hex(first), 'toBlock': hex(last), 'topics': topics}])
                if not isinstance(values, list):
                    raise IngestionError('invalid_response', 'Log response is not a list.')
                if len(values) >= 10000:
                    raise IngestionError('range_limit', 'The log response reached its result cap.')
                for row in values:
                    if not isinstance(row, dict) or row.get('removed') is not False:
                        raise IngestionError('removed_log', 'A log is pending or removed. The pinned range remains incomplete.')
                    tx_hash, block_hash = hash_value(row.get('transactionHash')), hash_value(row.get('blockHash'))
                    height, log_index = hexint(row.get('blockNumber')), hexint(row.get('logIndex'))
                    if not first <= height <= last:
                        raise IngestionError('log_range', 'A log does not belong to the requested range.')
                    topics = row.get('topics')
                    if (not isinstance(topics, list) or len(topics) not in (3, 4)
                            or not all(isinstance(t, str) for t in topics)
                            or topics[0].lower() != TRANSFER
                            or not re.fullmatch(r'0x[0-9a-fA-F]{40}', str(row.get('address', '')))
                            or topic not in [t.lower() for t in topics[1:3]]):
                        raise IngestionError('log_filter', 'The provider returned a log outside this address filter.')
                    records.append(Record('evm_log', f'{chain}:{tx_hash}:{log_index}:{block_hash}', row, index, tx_hash, height))
        except IngestionError as error:
            if error.code != 'range_limit' or span == 1:
                raise
            return Page([], {'block': first, 'span': max(1, span // 2)})
        return Page(records, {'block': last + 1, 'span': span}, last == end)
