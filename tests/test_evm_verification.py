"""Synthetic discovery verification: block membership, exact value and replay."""
import json

import httpx
import pytest

from finsoft.ingestion.domain import Fetch, Page, Record
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from ingestion_fixtures import MemoryCredentials

ADDRESS, RECIPIENT = '0x' + '11' * 20, '0x' + '22' * 20
TX, BLOCK = '0x' + '33' * 32, '0x' + '44' * 32


@pytest.mark.parametrize('member', [True, False])
def test_verify_known_set_requires_rpc_block_membership_and_preserves_candidates(tmp_path, member):
    calls = []
    amount = 123456789012345678901234567890
    def handle(request):
        data = json.loads(request.content); method = data['method']; calls.append(method)
        tx = {'hash': TX, 'from': ADDRESS, 'to': RECIPIENT, 'value': hex(amount),
              'blockHash': BLOCK, 'blockNumber': '0xb', 'chainId': '0x1', 'gasPrice': '0x1'}
        receipt = {'transactionHash': TX, 'from': ADDRESS, 'to': RECIPIENT,
                   'blockHash': BLOCK, 'blockNumber': '0xb', 'gasUsed': '0x5208', 'effectiveGasPrice': '0x1',
                   'status': '0x1', 'logs': []}
        if method == 'eth_chainId':
            value = '0x1'
        elif method == 'eth_getBlockByNumber':
            height = '0xc' if data['params'][0] == 'finalized' else data['params'][0]
            value = {'number': height, 'hash': BLOCK, 'timestamp': '0x65000000',
                     'transactions': [TX] if member else []}
        elif method == 'eth_getTransactionByHash':
            value = tx
        elif method == 'eth_getTransactionReceipt':
            value = receipt
        else:
            raise AssertionError('Unexpected method, including any fresh log scan')
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': data['id'], 'result': value})
    repository = IngestionRepository(tmp_path / 'ingestion.sqlite')
    credentials = MemoryCredentials()
    service = IngestionService(repository, credentials, httpx.MockTransport(handle))
    source = service.create_source(SourceInput(provider='infura', label='Synthetic EVM',
        config={'network': 'ethereum', 'address': ADDRESS, 'from_block': 10}))
    credentials.configure(repository, source)
    discovery = service.create_job(source['id'], JobInput())
    repository.save_page(discovery['id'], 'token_logs', Page([
        Record('evm_index_transaction', TX, {'hash': TX}, 0, TX, 11)], {}, True),
        [Fetch({'provider': 'synthetic'}, b'{"candidate":true}', 200)])
    repository.control(discovery['id'], 'cancel')
    verify = service.create_job(source['id'], JobInput(mode='verify'))
    assert [s['name'] for s in verify['streams']] == ['rpc_transactions']
    for _ in range(6):
        service.step(verify['id'])
        result = repository.job(verify['id'])
        if result['status'] not in ('queued', 'running'):
            break
    if member:
        assert result['status'] == 'completed_with_gaps'
        assert 'rpc_transactions' not in repository.checkpoints(source['id'])
        assert repository.records(source['id'])['total'] == 4
    else:
        assert result['status'] == 'blocked' and result['error_code'] == 'transaction_block_mismatch'
        assert result['streams'][0]['cursor'] == {}
        assert repository.records(source['id'])['total'] == 1
    assert 'eth_getLogs' not in calls


def test_verification_mode_does_not_silently_run_other_connector_jobs(tmp_path):
    service = IngestionService(IngestionRepository(tmp_path / 'ingestion.sqlite'))
    source = service.create_source(SourceInput(provider='tezos', label='Synthetic Tezos wallet', config={'address': 'tz1'+'a'*33}))
    with pytest.raises(ValueError, match='EVM source'):
        service.create_job(source['id'], JobInput(mode='verify'))


def test_execution_trace_access_failure_is_preserved_as_a_gap_not_an_empty_trace():
    from finsoft.ingestion.evm_verification import execution_page
    from finsoft.ingestion.transport import ProviderTransport
    tx = {'hash': TX, 'from': ADDRESS, 'to': RECIPIENT, 'value': '0x1', 'blockNumber': '0xb'}
    class Proof:
        def transaction_proof(self, source_id, tx_hash):
            assert source_id == 'wallet' and tx_hash == TX
            return {'evm_transaction': tx, 'evm_receipt': {'status': '0x1'}}
    def reject(request):
        data = json.loads(request.content)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': data['id'], 'error': {'code': -32601, 'message': 'not supported'}})
    transport = ProviderTransport({'api_key': 'a1'*16}, 10, lambda: '1', httpx.MockTransport(reject))
    result = execution_page({'id': 'wallet', 'config': {'network': 'ethereum'}}, {'plan': {'anchor': {'chain_id': 1}}},
                            {'cursor': {}}, transport, [TX, '0x'+'55'*32], Proof())
    assert result.records[0].family == 'coverage_gap'
    assert result.records[0].value['reason'] == 'execution_trace_unavailable'
    assert result.cursor == {'after': TX} and not result.checkpoint
    assert result.done and result.coverage_status == 'execution_trace_access_unavailable'
    assert len(transport.fetches) == 1
    assert transport.fetches and transport.fetches[0].status == 200
    with pytest.raises(ValueError):
        transport.rpc('ethereum', 'debug_traceTransaction', [TX, {'tracer': 'custom Javascript'}])


def test_base_contract_calls_can_be_verified_without_an_indexed_internal_candidate(tmp_path):
    credentials = MemoryCredentials()
    def handle(request):
        data = json.loads(request.content); method = data['method']
        assert request.url.host == 'base-mainnet.infura.io'
        if method == 'eth_chainId':
            value = '0x2105'
        elif method == 'eth_getBlockByNumber':
            value = {'number': '0xc', 'hash': BLOCK, 'timestamp': '0x65000000', 'transactions': [TX]}
        else:
            assert method == 'debug_traceTransaction'
            value = {'type':'CALL','from':ADDRESS,'to':RECIPIENT,'value':'0x0',
                     'calls':[{'type':'CALL','from':RECIPIENT,'to':ADDRESS,'value':'0x7b'}]}
        return httpx.Response(200,json={'jsonrpc':'2.0','id':data['id'],'result':value})
    repository = IngestionRepository(tmp_path/'input.sqlite')
    service = IngestionService(repository,credentials,httpx.MockTransport(handle))
    source = service.create_source(SourceInput(provider='infura',label='Synthetic Base',config={
        'network':'base','address':ADDRESS,'native_history':'disabled','from_block':0}))
    credentials.configure(repository,source)
    seed = service.create_job(source['id'],JobInput())
    tx = {'hash':TX,'blockNumber':'0xb','blockHash':BLOCK,'from':ADDRESS,'to':RECIPIENT,'value':'0x0','input':'0x12345678'}
    repository.save_page(seed['id'],'token_logs',Page([
        Record('evm_transaction','8453:'+TX,tx,0,TX,11),
        Record('evm_receipt','8453:'+TX,{'status':'0x1'},0,TX,11),
        Record('evm_transaction_block','8453:'+TX,{'hash':BLOCK},0,TX,11)],{},True),
        [Fetch({'provider':'synthetic'},b'{}',200)])
    repository.control(seed['id'],'cancel')
    assert repository.execution_candidates(source['id'],0,100,'') == [TX]
    verify = service.create_job(source['id'],JobInput(mode='verify_calls'))
    for _ in range(5):
        service.step(verify['id']); result = repository.job(verify['id'])
        if result['status'] not in ('queued','running'):
            break
    assert result['status'] == 'completed_with_gaps'
    assert repository.records(source['id'],family='evm_call_trace')['total'] == 1
    assert repository.execution_candidates(source['id'],0,100,'') == []
