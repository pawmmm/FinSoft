"""Bounded read batches preserve identities, errors and secret isolation."""
import json

import httpx
import pytest

from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.transport import ProviderTransport

KEY='a1'*16
QUERY={'address':'0x'+'11'*20,'fromBlock':'0x0','toBlock':'0x270f','topics':['0x'+'22'*32]}


def transport(handler):return ProviderTransport({'api_key':KEY},10,lambda:'1',httpx.MockTransport(handler))


def test_rpc_log_batch_matches_unordered_ids_and_saves_one_http_attempt_with_all_calls():
    def handle(request):
        assert request.url.host=='polygon-mainnet.infura.io'
        data=json.loads(request.content)
        assert len(data)==2 and all(row['method']=='eth_getLogs' for row in data)
        return httpx.Response(200,json=[{'id':2,'jsonrpc':'2.0','result':[{'logIndex':'0x2'}]},
                                        {'id':1,'jsonrpc':'2.0','result':[{'logIndex':'0x1'}]}])
    t=transport(handle);values=t.rpc_logs_batch('polygon',[QUERY,QUERY])
    assert values==[([{'logIndex':'0x1'}],0),([{'logIndex':'0x2'}],0)]
    assert len(t.fetches)==1 and t.fetches[0].request['rpc_calls']==2
    assert KEY not in json.dumps(t.fetches[0].request)


@pytest.mark.parametrize('responses',[
    [{'id':1,'jsonrpc':'2.0','result':[]}],
    [{'id':1,'jsonrpc':'2.0','result':[]},{'id':1,'jsonrpc':'2.0','result':[]}],
    [{'id':1,'jsonrpc':'2.0','result':[]},{'id':3,'jsonrpc':'2.0','result':[]}],
    [{'id':1,'jsonrpc':'2.0','result':[]},{'id':2,'jsonrpc':'1.0','result':[]}],
    [{'id':True,'jsonrpc':'2.0','result':[]},{'id':2,'jsonrpc':'2.0','result':[]}],
    {'id':1,'jsonrpc':'2.0','result':[]},
])
def test_missing_repeated_or_unrelated_batch_responses_hold_all_results(responses):
    t=transport(lambda _:httpx.Response(200,json=responses))
    with pytest.raises(IngestionError) as error:t.rpc_logs_batch('polygon',[QUERY,QUERY])
    assert error.value.code=='invalid_response' and len(t.fetches)==1


def test_one_range_error_holds_the_whole_batch_with_original_response_preserved():
    t=transport(lambda _:httpx.Response(200,json=[{'id':1,'jsonrpc':'2.0','result':[]},
        {'id':2,'jsonrpc':'2.0','error':{'code':-32602,'message':'range 10001 exceeds limit of 10000'}}]))
    with pytest.raises(IngestionError) as error:t.rpc_logs_batch('polygon',[QUERY,QUERY])
    assert error.value.code=='range_limit' and b'exceeds limit' in t.fetches[0].body


def test_a_single_rpc_call_uses_the_same_exact_range_error_classification():
    def handle(request):
        row=json.loads(request.content)
        return httpx.Response(200,json={'id':row['id'],'jsonrpc':'2.0','error':{'code':-32602,'message':'range 10001 exceeds limit of 10000'}})
    with pytest.raises(IngestionError) as error:transport(handle).rpc('polygon','eth_getLogs',[QUERY])
    assert error.value.code=='range_limit'


def test_rpc_log_batch_secret_echo_is_discarded():
    t=transport(lambda _:httpx.Response(200,json=[{'id':1,'jsonrpc':'2.0','result':KEY}]))
    with pytest.raises(IngestionError) as error:t.rpc_logs_batch('polygon',[QUERY])
    assert error.value.code=='credential_echo' and t.fetches[0].body==b''


def test_bare_gateway_rate_errors_are_retried_without_accepting_missing_ids():
    calls=[]
    def handle(request):
        calls.append(request)
        return httpx.Response(200,json=[{'code':-32005,'message':'Too Many Requests'}] if len(calls)==1 else
            [{'id':1,'jsonrpc':'2.0','result':[]}])
    t=transport(handle)
    assert t.rpc_logs_batch('polygon',[QUERY])==[([],1)] and len(t.fetches)==2


def test_persistent_batch_rate_errors_are_bounded_and_never_treated_as_range_caps():
    t=transport(lambda _:httpx.Response(200,json=[{'code':-32005,'message':'Too Many Requests'}]))
    with pytest.raises(IngestionError) as error:t.rpc_logs_batch('polygon',[QUERY])
    assert error.value.code=='provider_busy' and error.value.retryable and len(t.fetches)==3


def test_batches_reserve_weighted_capacity_at_the_send_boundary():
    reserved=[]
    t=transport(lambda _:httpx.Response(200,json=[{'id':i,'jsonrpc':'2.0','result':[]} for i in (1,2,3)]))
    t.throttle=lambda metadata:reserved.append(metadata)
    t.rpc_logs_batch('polygon',[QUERY]*3)
    from finsoft.ingestion.pacing import infura_credits
    assert len(reserved)==1 and infura_credits(reserved[0])==3*255


@pytest.mark.parametrize('changes',[{'fromBlock':True},{'toBlock':'0x2710'},{'address':'xpub'+'a'*107},
    {'topics':[['xpub'+'a'*107]]},{'topics':[]},{'callback':'https://other.invalid'}])
def test_unsafe_or_unbounded_log_batch_queries_never_reach_transport(changes):
    t=transport(lambda _:pytest.fail('Invalid log query must not reach a provider'))
    with pytest.raises(ValueError):t.rpc_logs_batch('polygon',[{**QUERY,**changes}])
    assert not t.fetches
