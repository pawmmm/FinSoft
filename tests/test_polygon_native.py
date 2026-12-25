"""Bor native logs capture contract value without duplicating root value or gas."""
import json

import httpx
import pytest

from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.polygon_native import CONTRACT, TRANSFER, TOKEN_TOPIC
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from ingestion_fixtures import MemoryCredentials

OWN, OTHER, ROUTER = '0x'+'11'*20, '0x'+'22'*20, '0x'+'55'*20
TX, BLOCK = '0x'+'33'*32, '0x'+'44'*32


def topic(value):return '0x'+'0'*24+value[2:]


def native_log(index, sender, recipient, amount, signature=TRANSFER):
    # Independent fixture balance snapshots, not outputs of the decoder.
    before_from, before_to = 10**30, 10**20
    if sender == recipient:
        before_to = before_from
    after_from = before_from if sender == recipient else before_from-amount
    after_to = before_to if sender == recipient else before_to+amount
    return {'address':CONTRACT,'topics':[signature,TOKEN_TOPIC,topic(sender),topic(recipient)],
            'data':'0x'+''.join(format(x,'064x') for x in [amount,before_from,before_to,after_from,after_to]),
            'logIndex':hex(index),'transactionHash':TX,'blockNumber':'0x50','blockHash':BLOCK,'removed':False}


def test_polygon_native_mode_splits_capped_ranges_checks_directions_and_verifies_new_hashes(tmp_path):
    requests=[];incoming=native_log(1,ROUTER,OWN,5*10**18)
    def respond(data):
        method=data['method'];params=data['params'];requests.append(data)
        if method=='eth_chainId':result='0x89'
        elif method=='eth_getBlockByNumber':
            height='0x64' if params[0]=='finalized' else params[0]
            result={'number':height,'hash':BLOCK,'timestamp':'0x65000000','transactions':[TX] if height=='0x50' else []}
        elif method=='eth_getLogs':
            query=params[0];assert query['address']==CONTRACT and query['topics'][1]==TOKEN_TOPIC
            first,last=int(query['fromBlock'],16),int(query['toBlock'],16)
            if last-first>50:
                return {'jsonrpc':'2.0','id':data['id'],'error':{'code':-32005,'message':'capped'}}
            result=[incoming] if first<=80<=last and len(query['topics'])==4 else []
        elif method=='eth_getTransactionByHash':
            result={'hash':TX,'from':OTHER,'to':ROUTER,'blockNumber':'0x50','blockHash':BLOCK,'value':'0x0','chainId':'0x89'}
        elif method=='eth_getTransactionReceipt':
            result={'transactionHash':TX,'from':OTHER,'to':ROUTER,'blockNumber':'0x50','blockHash':BLOCK,
                    'status':'0x1','gasUsed':'0x64','effectiveGasPrice':'0x64','logs':[incoming]}
        else:raise AssertionError('Native log discovery does not need trace access or block scanning')
        return {'jsonrpc':'2.0','id':data['id'],'result':result}
    def handle(request):
        body=json.loads(request.content)
        return httpx.Response(200,json=[respond(row) for row in body] if isinstance(body,list) else respond(body))
    repo=IngestionRepository(tmp_path/'input.sqlite');keys=MemoryCredentials()
    service=IngestionService(repo,keys,httpx.MockTransport(handle))
    source=service.create_source(SourceInput(provider='infura',label='Synthetic Polygon',config={
        'network':'polygon','address':OWN,'native_history':'protocol_logs'}))
    keys.configure(repo,source);job=service.create_job(source['id'],JobInput(mode='native_logs',request_limit=100))
    assert [s['name'] for s in job['streams']]==['polygon_native_logs','rpc_transactions']
    for _ in range(12):
        service.step(job['id']);job=repo.job(job['id'])
        if job['status'] not in ('queued','running'):break
    assert job['status']=='completed_with_gaps'
    assert len(repo.latest_values(source['id'],'evm_log'))==1
    assert len(repo.latest_values(source['id'],'evm_transaction_block'))==1
    assert set(repo.checkpoints(source['id']))=={'polygon_native_logs'}
    assert any(r['method']=='eth_getLogs' and int(r['params'][0]['toBlock'],16)<50 for r in requests)
    incremental=service.create_job(source['id'],JobInput(mode='incremental'))
    assert incremental['plan']['ranges']['polygon_native_logs']==[36,None]
    assert incremental['plan']['ranges']['rpc_transactions']==[0,None]
    repo.control(incremental['id'],'cancel')
    other=service.create_source(SourceInput(provider='infura',label='Wrong network',config={'network':'base','address':OWN}))
    with pytest.raises(ValueError):service.create_job(other['id'],JobInput(mode='native_logs'))
