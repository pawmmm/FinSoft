"""Monad mainnet identity, explicit finality provenance and gas-limit charging."""
import json

import httpx
import pytest

from finsoft.ingestion.domain import NETWORKS
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from finsoft.ingestion.transport import ProviderTransport
from ingestion_fixtures import MemoryCredentials

OWN, OTHER = '0x'+'11'*20, '0x'+'22'*20
TX, BLOCK = '0x'+'33'*32, '0x'+'44'*32


@pytest.mark.parametrize('fault', [None,'chain','genesis','finality'])
def test_monad_checks_mainnet_genesis_and_gets_finality_without_sending_credentials_to_public_rpc(tmp_path, fault):
    calls=[]
    def handle(request):
        body=json.loads(request.content);method,params=body['method'],body['params']
        calls.append((request.url.host,method,params))
        assert 'latest' not in params
        if request.url.host=='rpc.monad.xyz':
            assert method=='eth_getBlockByNumber' and params==['finalized',False]
            assert 'authorization' not in request.headers and '/v3/' not in request.url.path
            result=None if fault=='finality' else {'number':'0x64','hash':BLOCK,'timestamp':'0x65000000','transactions':[]}
        else:
            assert request.url.host=='monad-mainnet.infura.io'
            assert request.url.path.startswith('/v3/') and 'authorization' in request.headers
            if method=='eth_chainId':result='0x1' if fault=='chain' else '0x8f'
            elif method=='eth_getBlockByNumber':
                height=params[0]
                result={'number':height,'hash':BLOCK if height!='0x0' or fault=='genesis' else NETWORKS['monad']['genesis_hash'],
                        'timestamp':'0x65000000','transactions':[]}
            elif method=='eth_getLogs':result=[]
            elif method=='eth_getBalance':result=hex(10**18)
            elif method=='eth_getTransactionCount':result='0x0'
            else:raise AssertionError('Unexpected or mutating RPC method')
        return httpx.Response(200,json={'jsonrpc':'2.0','id':body['id'],'result':result})
    repo=IngestionRepository(tmp_path/'input.sqlite');keys=MemoryCredentials()
    service=IngestionService(repo,keys,httpx.MockTransport(handle))
    source=service.create_source(SourceInput(provider='infura',label='Synthetic Monad',config={'network':'monad','address':OWN}))
    keys.configure(repo,source);keys.values[source['credential_id']]['api_secret']='synthetic-extra-secret'
    job=service.create_job(source['id'],JobInput())
    for _ in range(8):
        service.step(job['id']);job=repo.job(job['id'])
        if job['status'] not in ('queued','running'):break
    if fault:
        assert job['status']=='blocked'
        assert job['error_code']==('finality_unavailable' if fault=='finality' else 'wrong_network')
        assert repo.records(source['id'])['total']==0
    else:
        assert job['status']=='completed'
        assert repo.latest_values(source['id'],'evm_balance')[0]['balance_wei']==str(10**18)
        with repo.connection() as db:
            reads=[json.loads(r[0]) for r in db.execute('SELECT request_json FROM fetches')]
        finality=[r for r in reads if r.get('parameters')==['finalized',False]]
        assert len(finality)==1 and finality[0]['provider']=='evm_public'
        assert any(r.get('method')=='eth_getBalance' and r['provider']=='infura' for r in reads)


def test_monad_bounded_trace_route_sends_no_infura_authentication_to_public_node():
    def handle(request):
        assert request.url.host=='rpc.monad.xyz' and request.url.path=='/'
        assert 'authorization' not in request.headers
        value=json.loads(request.content)
        assert value['method']=='debug_traceTransaction'
        assert value['params']==[TX,{'tracer':'callTracer','timeout':'10s'}]
        return httpx.Response(200,json={'jsonrpc':'2.0','id':value['id'],'result':{'type':'CALL'}})
    transport=ProviderTransport({'api_key':'synthetic-key-123456','api_secret':'synthetic-secret'},10,lambda:'',httpx.MockTransport(handle))
    value,_=transport.rpc('monad','debug_traceTransaction',[TX,{'tracer':'callTracer','timeout':'10s'}])
    assert value['type']=='CALL' and transport.fetches[0].request['provider']=='evm_public'
    with pytest.raises(ValueError):transport.rpc('monad','debug_traceTransaction',[TX,{}])
