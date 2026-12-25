"""Temporary RPC envelopes never become empty history or permanent access gaps."""
import json

import httpx
import pytest

from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.transport import ProviderTransport

TEMPORARY = {'code': -32603, 'message': 'service temporarily unavailable'}


def make(handler, budget=10):
    return ProviderTransport({'api_key': 'a1'*16}, budget, lambda: '', httpx.MockTransport(handler))


def test_temporary_header_errors_retry_with_fresh_ids_and_preserve_each_response():
    ids = []
    def handle(request):
        value = json.loads(request.content); ids.append(value['id'])
        result = {'error': TEMPORARY} if len(ids) == 1 else {'result': {'number': '0xb'}}
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': value['id'], **result})
    transport = make(handle)
    assert transport.rpc('polygon', 'eth_getBlockByNumber', ['0xb', False]) == ({'number': '0xb'}, 1)
    assert ids == [1, 2] and len(transport.fetches) == 2
    assert json.loads(transport.fetches[0].body)['error'] == TEMPORARY


@pytest.mark.parametrize('method,attempts', [('eth_getBlockByNumber', 3), ('eth_getTransactionByHash', 1)])
def test_persistent_temporary_errors_hold_after_bounded_attempts(method, attempts):
    def handle(request):
        value = json.loads(request.content)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': value['id'], 'error': TEMPORARY})
    transport = make(handle)
    with pytest.raises(IngestionError) as error: transport.rpc('polygon', method, [])
    assert error.value.code == 'provider_busy' and error.value.retryable
    assert len(transport.fetches) == attempts


def test_retry_attempts_respect_the_existing_request_budget():
    def handle(request):
        value = json.loads(request.content)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': value['id'], 'error': TEMPORARY})
    transport = make(handle, 2)
    with pytest.raises(IngestionError) as error: transport.rpc('polygon', 'eth_getBlockByNumber', ['0xb', False])
    assert error.value.code == 'request_budget' and len(transport.fetches) == 2


def test_existing_http_retries_are_not_multiplied_by_rpc_service_retries():
    transport = make(lambda _: httpx.Response(503, json={'unavailable': True}))
    with pytest.raises(IngestionError) as error: transport.rpc('polygon', 'eth_getBlockByNumber', ['0xb', False])
    assert error.value.code == 'provider_busy' and len(transport.fetches) == 3


def test_method_denial_still_holds_after_one_request():
    def handle(request):
        value = json.loads(request.content)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': value['id'],
                                       'error': {'code': -32601, 'message': 'method not supported'}})
    transport = make(handle)
    with pytest.raises(IngestionError) as error: transport.rpc('polygon', 'eth_getBlockByNumber', ['0xb', False])
    assert error.value.code == 'rpc_rejected' and len(transport.fetches) == 1


def test_temporary_error_with_wrong_rpc_identity_is_not_accepted_as_a_retryable_result():
    transport = make(lambda _: httpx.Response(200, json={'jsonrpc': '2.0', 'id': 999, 'error': TEMPORARY}))
    with pytest.raises(IngestionError) as error: transport.rpc('polygon', 'eth_getBlockByNumber', ['0xb', False])
    assert error.value.code == 'invalid_response' and len(transport.fetches) == 1


def test_partial_temporary_batch_retries_whole_page_without_accepting_early_results():
    calls = []
    def handle(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(200, json=[{'jsonrpc': '2.0', 'id': 1, 'result': [{'uncommitted': True}]},
                                            {'jsonrpc': '2.0', 'id': 2, 'error': TEMPORARY}])
        return httpx.Response(200, json=[{'jsonrpc': '2.0', 'id': i, 'result': []} for i in (1, 2)])
    query = {'address': '0x'+'11'*20, 'fromBlock': '0x0', 'toBlock': '0xb', 'topics': ['0x'+'22'*32]}
    transport = make(handle)
    assert transport.rpc_logs_batch('polygon', [query, query]) == [([], 1), ([], 1)]
    assert len(calls) == len(transport.fetches) == 2
    assert b'uncommitted' in transport.fetches[0].body


@pytest.mark.parametrize('persistent', [False, True])
def test_standard_internal_log_error_has_bounded_retries_and_never_becomes_empty_history(persistent):
    calls = []
    def handle(request):
        value = json.loads(request.content); calls.append(value)
        failure = persistent or len(calls) == 1
        result = {'error': {'code': -32603, 'message': 'Internal error'}} if failure else {'result': []}
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': value['id'], **result})
    transport = make(handle)
    query = [{'fromBlock': '0x1', 'toBlock': '0x2', 'topics': ['0x'+'22'*32, '0x'+'33'*32]}]
    if persistent:
        with pytest.raises(IngestionError) as failure: transport.rpc('polygon', 'eth_getLogs', query)
        assert failure.value.retryable and failure.value.code == 'provider_busy' and len(calls) == 3
    else:
        assert transport.rpc('polygon', 'eth_getLogs', query) == ([], 1) and len(calls) == 2
    assert [c['id'] for c in calls] == list(range(1, len(calls)+1))
    assert json.loads(transport.fetches[0].body)['error']['message'] == 'Internal error'


def test_internal_error_batch_retries_all_calls_before_returning_the_page():
    sends = []
    def handle(request):
        calls = json.loads(request.content); sends.append(calls)
        return httpx.Response(200, json=[{'jsonrpc': '2.0', 'id': c['id'],
            **({'error': {'code': -32603, 'message': 'Internal error'}} if len(sends) == 1 and c['id'] == 2 else {'result': []})}
            for c in calls])
    query = {'fromBlock': '0x1', 'toBlock': '0x2', 'topics': ['0x'+'22'*32, '0x'+'33'*32]}
    transport = make(handle)
    assert transport.rpc_logs_batch('polygon', [query, query]) == [([], 1), ([], 1)]
    assert len(sends) == len(transport.fetches) == 2
