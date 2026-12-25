"""Known-set block fallback retains failures and rejects mismatched identities."""
import json

import httpx
import pytest

from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.evm_verification import transaction_page
from finsoft.ingestion.transport import ProviderTransport

TX, BLOCK = '0x'+'33'*32, '0x'+'44'*32
SENDER, RECIPIENT = '0x'+'11'*20, '0x'+'22'*20


def run(*, failure='temporary', defect=None):
    calls = []
    def handle(request):
        data = json.loads(request.content)
        method = data['method']; calls.append((method, data['params']))
        tx = {'hash': TX, 'blockHash': BLOCK, 'blockNumber': '0xb', 'transactionIndex': '0x0',
              'from': SENDER, 'to': RECIPIENT, 'value': hex(10**18), 'chainId': '0x89'}
        receipt = {'transactionHash': TX, 'blockHash': BLOCK, 'blockNumber': '0xb',
                   'transactionIndex': '0x0', 'from': SENDER, 'to': RECIPIENT, 'status': '0x1',
                   'gasUsed': '0x5208', 'effectiveGasPrice': '0x1', 'logs': []}
        block = {'hash': BLOCK, 'number': '0xb', 'timestamp': '0x65000000', 'transactions': [tx]}
        if method == 'eth_getTransactionByHash':
            if failure != 'null':
                return httpx.Response(200, json={'jsonrpc': '2.0', 'id': data['id'],
                    'error': {'code': -32603 if failure == 'temporary' else -32601,
                              'message': 'service temporarily unavailable' if failure == 'temporary' else 'not supported'}})
            value = None
        elif method == 'eth_getTransactionReceipt':
            if defect == 'receipt_hash': receipt['transactionHash'] = '0x'+'55'*32
            if defect == 'outside_range': receipt['blockNumber'] = '0x1'
            if defect == 'receipt_position': receipt['transactionIndex'] = '0x1'
            value = receipt
        elif method == 'eth_getBlockByNumber':
            assert data['params'] == ['0xb', True]
            if defect == 'block_hash': block['hash'] = '0x'+'55'*32
            if defect == 'block_height': block['number'] = '0xc'
            if defect == 'membership': block['transactions'] = []
            if defect == 'duplicate': block['transactions'].append(dict(tx))
            if defect == 'transaction_position': tx['transactionIndex'] = '0x1'
            if defect == 'transaction_height': tx['blockNumber'] = '0xc'
            if defect == 'endpoints': tx['from'] = RECIPIENT
            if defect == 'wrong_chain': tx['chainId'] = '0x1'
            if defect == 'hash_only': block['transactions'] = [TX]
            value = block
        else:
            raise AssertionError('Only the existing fixed-provider read methods are allowed')
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': data['id'], 'result': value})
    transport = ProviderTransport({'api_key': 'a1'*16}, 10, lambda: '', httpx.MockTransport(handle))
    source = {'id': 'wallet', 'config': {'network': 'polygon'}}
    job = {'plan': {'ranges': {'rpc_transactions': [10, 12]}, 'anchor': {'chain_id': 137}}}
    result = transaction_page(source, job, {'name': 'rpc_transactions', 'cursor': {}}, transport, [TX])
    return result, transport, calls


@pytest.mark.parametrize('failure', ['temporary', 'null'])
def test_full_block_lookup_proves_exact_transaction_and_retains_failed_attempt(failure):
    result, transport, calls = run(failure=failure)
    assert result.cursor == {'after': TX} and not result.checkpoint
    assert [row.family for row in result.records] == ['evm_transaction', 'evm_receipt', 'evm_transaction_block']
    assert [row.fetch_index for row in result.records] == [2, 1, 2]
    assert len(transport.fetches) == 3
    assert [method for method, _ in calls] == ['eth_getTransactionByHash', 'eth_getTransactionReceipt', 'eth_getBlockByNumber']
    assert transport.fetches[2].request['parameters'] == ['0xb', True]
    assert json.loads(transport.fetches[0].body).get('error') if failure == 'temporary' else json.loads(transport.fetches[0].body)['result'] is None


@pytest.mark.parametrize('defect', ['receipt_hash', 'outside_range', 'receipt_position',
    'block_hash', 'block_height', 'membership', 'duplicate', 'transaction_position',
    'transaction_height', 'endpoints', 'wrong_chain', 'hash_only'])
def test_full_block_fallback_never_advances_after_conflicting_proofs(defect):
    with pytest.raises(IngestionError):
        run(defect=defect)


def test_permanent_method_denial_is_preserved_without_fallback_attempt():
    with pytest.raises(IngestionError) as error:
        run(failure='denied')
    assert error.value.code == 'rpc_rejected'
