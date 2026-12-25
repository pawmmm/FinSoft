"""Read-only RPC verification of an already discovered transaction set.

An explorer supplies candidates, never the principal amount or block time in
this pass. Transaction, receipt and containing block must agree before the
cursor advances. Verification is not address-history discovery or tax approval.
"""
import json
import re

from .domain import IngestionError, Page, Record
from .providers import hash_value, hexint


def transaction_page(source, job, stream, transport, hashes):
    network = source['config']['network']
    plan, records = job['plan'], []
    start, end = plan['ranges'][stream['name']]
    after = stream['cursor'].get('after', '')
    chain = plan['anchor']['chain_id']
    for tx_hash in hashes:
        try:
            tx, tx_fetch = transport.rpc(network, 'eth_getTransactionByHash', [tx_hash])
        except IngestionError as error:
            # Some historical hash lookups fail although the same provider
            # retains the receipt and the full canonical containing block.
            # Preserve the failed response and use that block only for this
            # narrowly identified failure. Authentication/rate/budget errors
            # still hold the page; no alternate provider or latest block is used.
            if error.code not in ('rpc_rejected', 'provider_busy') or not transport.fetches:
                raise
            value = json.loads(transport.fetches[-1].body)
            failure = value.get('error', {})
            if (not isinstance(failure, dict) or failure.get('code') != -32603
                    or str(failure.get('message', '')).lower() != 'service temporarily unavailable'):
                raise
            tx, tx_fetch = None, None
        receipt, receipt_fetch = transport.rpc(network, 'eth_getTransactionReceipt', [tx_hash])
        if not isinstance(receipt, dict) or hash_value(receipt.get('transactionHash')) != tx_hash:
            raise IngestionError('transaction_missing', 'A discovered transaction has no matching RPC receipt.')
        full_block = tx is None
        if full_block:
            height = hexint(receipt.get('blockNumber'))
            block_hash = hash_value(receipt.get('blockHash'))
            if not start <= height <= end:
                raise IngestionError('transaction_block_mismatch', 'The RPC receipt is outside the pinned verification range.')
            block, block_fetch = transport.rpc(network, 'eth_getBlockByNumber', [hex(height), True])
            if (not isinstance(block, dict) or not isinstance(block.get('transactions'), list)
                    or any(not isinstance(value, dict) for value in block['transactions'])):
                raise IngestionError('transaction_block_mismatch', 'The containing RPC block omitted its full transactions.')
            matches = [(i, value) for i, value in enumerate(block['transactions'])
                       if hash_value(value.get('hash')) == tx_hash]
            if len(matches) != 1:
                raise IngestionError('transaction_block_mismatch', 'The full containing block did not uniquely confirm the requested transaction.')
            position, tx = matches[0]
            if (hexint(tx.get('transactionIndex')) != position
                    or receipt.get('transactionIndex') is not None and hexint(receipt['transactionIndex']) != position):
                raise IngestionError('transaction_block_mismatch', 'The full-block transaction and receipt positions disagree.')
            tx_fetch = block_fetch
        if not isinstance(tx, dict) or hash_value(tx.get('hash')) != tx_hash:
            raise IngestionError('transaction_missing', 'A discovered transaction has no matching RPC transaction.')
        height = hexint(tx.get('blockNumber'))
        block_hash = hash_value(tx.get('blockHash'))
        if (not start <= height <= end or hexint(receipt.get('blockNumber')) != height
                or hash_value(receipt.get('blockHash')) != block_hash):
            raise IngestionError('transaction_block_mismatch', 'The RPC transaction and receipt do not agree on a block in the pinned range.')
        if not full_block:
            block, block_fetch = transport.rpc(network, 'eth_getBlockByNumber', [hex(height), False])
        if (not isinstance(block, dict) or hexint(block.get('number')) != height
                or hash_value(block.get('hash')) != block_hash
                or not isinstance(block.get('transactions'), list)
                or tx_hash not in [hash_value(value.get('hash') if isinstance(value, dict) else value)
                                   for value in block['transactions']]):
            raise IngestionError('transaction_block_mismatch', 'The requested transaction was not confirmed by its containing RPC block.')
        hexint(block.get('timestamp')); hexint(tx.get('value'))
        for field in ('from', 'to'):
            addr = tx.get(field)
            if (field == 'to' and addr is None):
                if receipt.get(field) is not None:
                    raise IngestionError('transaction_endpoint_mismatch', 'Contract-creation endpoints do not match.')
                continue
            if (not re.fullmatch(r'0x[0-9a-fA-F]{40}', str(addr))
                    or str(receipt.get(field, '')).lower() != addr.lower()):
                raise IngestionError('transaction_endpoint_mismatch', 'The RPC transaction and receipt endpoints do not match.')
        if tx.get('chainId') is not None and hexint(tx['chainId']) != chain:
            raise IngestionError('wrong_network', 'The RPC transaction belongs to a different chain ID.')
        key = f'{chain}:{tx_hash}'
        records.extend([
            Record('evm_transaction', key, tx, tx_fetch, tx_hash, height),
            Record('evm_receipt', key, receipt, receipt_fetch, tx_hash, height),
            Record('evm_transaction_block', key, block, block_fetch, tx_hash, height),
        ])
        after = tx_hash
    return Page(records, {'after': after}, not hashes,
                'verified_discovered_transactions_only', False)


def execution_page(source, job, stream, transport, hashes, repository):
    network = source['config']['network']; chain = job['plan']['anchor']['chain_id']
    records, after = [], stream['cursor'].get('after', '')
    for tx_hash in hashes:
        proof = repository.transaction_proof(source['id'], tx_hash)
        tx, receipt = proof['evm_transaction'], proof['evm_receipt']
        height = hexint(tx['blockNumber'])
        try:
            value, fetch = transport.rpc(network, 'debug_traceTransaction', [tx_hash, {'tracer': 'callTracer', 'timeout': '10s'}])
        except IngestionError as error:
            if (error.retryable or error.code in ('request_budget', 'credential_echo', 'credentials_invalid', 'credentials_unavailable', 'app_stopping')
                    or error.code not in ('rpc_rejected', 'provider_http') or not transport.fetches):
                raise
            records.append(Record('coverage_gap', f'trace:{chain}:{tx_hash}',
                {'reason': 'execution_trace_unavailable', 'network': network, 'transaction_hash': tx_hash,
                 'provider_error_code': error.code}, len(transport.fetches)-1, tx_hash, height))
            # A denied method/access scope is not fixed by spending requests on
            # every other hash. Leave the remaining candidate set untraced and
            # record the whole verification batch as explicitly incomplete.
            return Page(records, {'after': tx_hash}, True, 'execution_trace_access_unavailable', False)
        else:
            recipient = tx.get('to') or receipt.get('contractAddress')
            if (not isinstance(value, dict) or value.get('type') not in ('CALL', 'CREATE', 'CREATE2')
                    or str(value.get('from', '')).lower() != tx['from'].lower()
                    or str(value.get('to', '')).lower() != str(recipient).lower()
                    or hexint(value.get('value', '0x0')) != hexint(tx['value'])):
                raise IngestionError('trace_identity', 'The execution trace root does not match its RPC transaction.')
            if receipt.get('status') is not None and (not bool(value.get('error'))) != (hexint(receipt['status']) == 1):
                raise IngestionError('trace_status', 'RPC receipt and call trace disagree on execution status.')
            records.append(Record('evm_call_trace', f'{chain}:{tx_hash}', value, fetch, tx_hash, height))
        after = tx_hash
    return Page(records, {'after': after}, not hashes, 'execution_trace_candidates_only', False)
