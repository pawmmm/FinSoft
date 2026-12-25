"""Capacity retries must never skip a block or change other ingestion work."""
from copy import deepcopy
import hashlib
import json
import sys

import httpx
import pytest

from finsoft.ingestion import __main__ as cli
from finsoft.ingestion.domain import IngestionError, LogQueryUnavailable, Page, encode
from finsoft.ingestion.evm_token_history import page
from finsoft.ingestion.evm_token_retry import narrowed_cursor
from finsoft.ingestion.providers import TRANSFER
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.transport import ProviderTransport

A, B, TOKEN = ['0x' + v * 20 for v in ('11', '22', 'aa')]


def plan(source, end=20000):
    wallets = [{'source_id': source['id'], 'address': source.get('config', {}).get('address', A), 'from_block': 0}]
    return {'prepared': True, 'anchor': {'chain_id': 56, 'block_number': end, 'block_hash': '0x' + 'ee' * 32},
            'token_wallets': wallets, 'token_scope_sha256': hashlib.sha256(encode(wallets).encode()).hexdigest(),
            'ranges': {'token_history': [0, end]}}


def setup(tmp_path):
    repo = IngestionRepository(tmp_path / 'ingestion.sqlite')
    source = repo.add_source('BSC wallet', 'infura', None,
                             {'network': 'binance-smart-chain', 'address': A, 'from_block': 0})
    job = repo.create_job(source['id'], 'discover_tokens', plan(source), ['token_history'], 1000)
    repo.save_page(job['id'], 'token_history', Page([], {'block': 100, 'span': 5000}, checkpoint=False), [])
    repo.fail(job['id'], 'token_history', IngestionError('provider_busy', 'Temporary provider error.', True), [])
    return repo, source, repo.job(job['id'])


def state(repo):
    with repo.connection() as db:
        tables = [x[0] for x in db.execute("select name from sqlite_master where type='table' order by name")]
        return {t: sorted([dict(row) for row in db.execute('select * from ' + t)], key=repr) for t in tables}


def test_blocked_refinement_preserves_all_other_rows_and_only_changes_request_granularity(tmp_path):
    repo, source, job = setup(tmp_path)
    other = repo.add_source('Unrelated running wallet', 'infura', None,
                            {'network': 'binance-smart-chain', 'address': B, 'from_block': 0})
    other_job = repo.create_job(other['id'], 'discover_tokens', plan(other), ['token_history'], 1000)
    repo.save_page(other_job['id'], 'token_history', Page([], {'block': 50, 'span': 100}, checkpoint=False), [])
    before = state(repo)
    audit = repo.narrow_blocked_token_query(job['id'], 100, 5000, 2500)
    after = state(repo)
    expected = deepcopy(before)
    row = next(x for x in expected['job_streams'] if x['job_id'] == job['id'])
    row['cursor_json'] = encode({'block': 100, 'span': 2500})
    assert after == expected
    assert audit['before_cursor'] == {'block': 100, 'span': 5000}
    assert audit['after_cursor'] == {'block': 100, 'span': 2500}
    assert audit['plan_sha256'] == hashlib.sha256(encode(job['plan']).encode()).hexdigest()
    assert not audit['block_advanced'] and not audit['job_resumed']
    current = repo.control(job['id'], 'resume')
    assert current['status'] == 'queued' and current['plan'] == job['plan']
    assert current['streams'][0]['cursor'] == audit['after_cursor']
    assert repo.job(other_job['id'])['status'] == 'running'
    with pytest.raises(IngestionError):
        repo.narrow_blocked_token_query(job['id'], 100, 2500, 1250)


@pytest.mark.parametrize('status', ['queued', 'running', 'paused', 'completed', 'completed_with_gaps', 'cancelled'])
def test_refinement_cannot_touch_live_or_terminal_jobs(tmp_path, status):
    repo, _, job = setup(tmp_path)
    with repo.connection(True) as db:
        db.execute('update jobs set status=? where id=?', (status, job['id']))
    before = state(repo)
    with pytest.raises(IngestionError):
        repo.narrow_blocked_token_query(job['id'], 100, 5000, 2500)
    assert state(repo) == before


@pytest.mark.parametrize('kind', ['reorg', 'credentials_missing', 'rpc_rejected', 'invalid_response'])
def test_refinement_cannot_clear_unrelated_failures(tmp_path, kind):
    repo, _, job = setup(tmp_path)
    with repo.connection(True) as db:
        db.execute('update jobs set error_code=? where id=?', (kind, job['id']))
    before = state(repo)
    with pytest.raises(IngestionError):
        repo.narrow_blocked_token_query(job['id'], 100, 5000, 2500)
    assert state(repo) == before


@pytest.mark.parametrize('block,span,new', [(101, 5000, 2500), (100, 4999, 2500),
    (100, 5000, 5000), (100, 5000, 5001), (100, 5000, 0), (100, 5000, True),
    (True, 5000, 2500), (100, '5000', 2500)])
def test_expected_cursor_and_strict_size_bounds_are_atomic(tmp_path, block, span, new):
    repo, _, job = setup(tmp_path)
    before = state(repo)
    with pytest.raises((IngestionError, ValueError)):
        repo.narrow_blocked_token_query(job['id'], block, span, new)
    assert state(repo) == before


@pytest.mark.parametrize('mutation', ['scope', 'chain', 'outside', 'completed_stream', 'bool_cursor'])
def test_changed_plan_or_stream_stays_held(tmp_path, mutation):
    repo, _, job = setup(tmp_path)
    with repo.connection(True) as db:
        p = deepcopy(job['plan'])
        if mutation == 'scope':
            p['token_wallets'][0]['address'] = B
        elif mutation == 'chain':
            p['anchor']['chain_id'] = 1
        elif mutation == 'outside':
            p['ranges']['token_history'] = [200, 20000]
        elif mutation == 'completed_stream':
            db.execute("update job_streams set status='completed' where job_id=?", (job['id'],))
        elif mutation == 'bool_cursor':
            db.execute('update job_streams set cursor_json=? where job_id=?', (encode({'block': True, 'span': 5000}), job['id']))
        db.execute('update jobs set plan_json=? where id=?', (encode(p), job['id']))
    before = state(repo)
    with pytest.raises((IngestionError, ValueError)):
        repo.narrow_blocked_token_query(job['id'], 100, 5000, 2500)
    assert state(repo) == before


def test_concurrent_reservation_prevents_refinement(tmp_path):
    repo, source, job = setup(tmp_path)
    # Simulate a competing reservation appearing before this operation acquires
    # its write transaction. Normal create_job already prevents this overlap.
    other = repo.add_source('Competing group wallet', 'infura', None,
                            {'network': 'binance-smart-chain', 'address': B, 'from_block': 0})
    competing = plan(other)
    competing['token_wallets'].extend(job['plan']['token_wallets'])
    competing['token_scope_sha256'] = hashlib.sha256(encode(competing['token_wallets']).encode()).hexdigest()
    with repo.connection(True) as db:
        db.execute("insert into jobs(id,source_id,mode,status,plan_json,request_limit,created_at,updated_at) values(?,?,?,'running',?,1000,'x','x')",
                   ('competing', other['id'], 'discover_tokens', encode(competing)))
    before = state(repo)
    with pytest.raises(IngestionError, match='Another unfinished job'):
        repo.narrow_blocked_token_query(job['id'], 100, 5000, 2500)
    assert state(repo) == before


def argv(repo, job, report, block=100):
    return ['ingestion', '--database', str(repo.path), 'narrow-token-query', '--job', job['id'],
            '--expected-block', str(block), '--expected-span', '5000', '--max-blocks', '2500', '--report', str(report)]


def test_cli_does_not_start_or_recover_worker_and_requires_fresh_report(tmp_path, monkeypatch):
    repo, _, job = setup(tmp_path)
    report = tmp_path / 'audit.json'
    monkeypatch.setattr(IngestionRepository, 'recover', lambda *a: pytest.fail('No recovery permitted'))
    from finsoft.ingestion.service import IngestionService
    monkeypatch.setattr(IngestionService, 'start', lambda *a: pytest.fail('No second worker permitted'))
    monkeypatch.setattr(sys, 'argv', argv(repo, job, report))
    cli.main()
    assert json.loads(report.read_text())['after_cursor'] == {'block': 100, 'span': 2500}
    assert report.stat().st_mode & 0o777 == 0o600
    before = state(repo)
    with pytest.raises(SystemExit):
        cli.main()
    assert state(repo) == before
    assert repo.job(job['id'])['status'] == 'blocked'


def test_cli_rejected_expected_page_has_durable_rejection_audit(tmp_path, monkeypatch):
    repo, _, job = setup(tmp_path)
    before = state(repo)
    report = tmp_path / 'rejected.json'
    monkeypatch.setattr(sys, 'argv', argv(repo, job, report, block=101))
    with pytest.raises(SystemExit):
        cli.main()
    assert state(repo) == before
    assert json.loads(report.read_text())['status'] == 'rejected'
    assert json.loads(report.read_text())['state_changed'] is False


def test_temporary_BSC_log_failure_retries_then_halves_without_losing_boundary_logs():
    source = {'id': 'wallet', 'provider': 'infura', 'config': {'network': 'binance-smart-chain'}}
    job = {'plan': plan(source, end=199)}
    calls = []
    heights = [0, 49, 50, 99, 100, 149, 150, 199]
    logs = [{'address': TOKEN, 'topics': [TRANSFER, '0x' + '0' * 24 + A[2:], '0x' + '0' * 24 + B[2:]],
             'data': '0x' + '0' * 63 + '1', 'removed': False, 'transactionHash': '0x' + f'{h + 1:064x}',
             'blockHash': '0x' + f'{h + 2:064x}', 'blockNumber': hex(h), 'logIndex': '0x0', 'transactionIndex': '0x0'} for h in heights]
    def handler(request):
        rpc = json.loads(request.content)
        q = rpc['params'][0]
        low, high = int(q['fromBlock'], 16), int(q['toBlock'], 16)
        calls.append((low, high))
        if high - low + 1 > 50:
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': rpc['id'], 'error': {'code': -32603, 'message': 'service temporarily unavailable'}})
        result = [x for x in logs if low <= int(x['blockNumber'], 16) <= high and len(q['topics']) == 2]
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': rpc['id'], 'result': result})
    transport = ProviderTransport({'api_key': 'synthetic-key-12345'}, 50, lambda: None, httpx.MockTransport(handler), log_batch_size=1)
    retry = page(source, job, {'name': 'token_history', 'cursor': {'block': 0, 'span': 100}}, transport)
    assert retry.records == [] and retry.cursor == {'block': 0, 'span': 50}
    assert not retry.done and not retry.checkpoint
    assert calls == [(0, 99)] * 3 and len(transport.fetches) == 3
    result = page(source, job, {'name': 'token_history', 'cursor': retry.cursor}, transport)
    assert result.done and result.cursor == {'block': 200, 'span': 50}
    returned_logs = [x for x in result.records if x.family == 'evm_log']
    assert sorted(int(x.value['blockNumber'], 16) for x in returned_logs) == heights
    assert all(f.body for f in transport.fetches) and len(transport.fetches) == 11


@pytest.mark.parametrize('network,method,error', [
    ('ethereum', 'eth_getBalance', {'code': -32603, 'message': 'service temporarily unavailable'}),
    ('binance-smart-chain', 'eth_getBalance', {'code': -32603, 'message': 'service temporarily unavailable'}),
    ('binance-smart-chain', 'eth_getLogs', {'code': -32000, 'message': 'rate limit'}),
    ('binance-smart-chain', 'eth_getLogs', {'code': -32603, 'message': 'unknown internal error'}),
])
def test_capacity_signal_does_not_reclassify_other_methods_networks_or_errors(network, method, error):
    def handler(request):
        rpc = json.loads(request.content)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': rpc['id'], 'error': error})
    transport = ProviderTransport({'api_key': 'synthetic-key-12345'}, 10, lambda: None, httpx.MockTransport(handler))
    with pytest.raises(IngestionError) as failure:
        transport.rpc(network, method, [])
    assert not isinstance(failure.value, LogQueryUnavailable)


def test_single_block_unavailability_stays_blocked_instead_of_looping():
    class Unavailable:
        def rpc_logs_batch(self, *args):
            raise LogQueryUnavailable()
    source = {'id': 'wallet', 'provider': 'infura', 'config': {'network': 'binance-smart-chain'}}
    with pytest.raises(LogQueryUnavailable):
        page(source, {'plan': plan(source, 10)}, {'name': 'token_history', 'cursor': {'block': 5, 'span': 1}}, Unavailable())


@pytest.mark.parametrize('mutation', ['list', 'null', 'late_identity'])
def test_invalid_response_identity_cannot_become_a_capacity_retry(mutation):
    calls = []
    def handler(request):
        rpc = json.loads(request.content)
        calls.append(rpc)
        if mutation == 'list':
            return httpx.Response(200, json=[])
        if mutation == 'null':
            return httpx.Response(200, content=b'null')
        return httpx.Response(200, json={'jsonrpc': '2.0',
            'id': rpc['id'] if len(calls) < 3 else rpc['id'] + 1,
            'error': {'code': -32603, 'message': 'service temporarily unavailable'}})
    transport = ProviderTransport({'api_key': 'synthetic-key-12345'}, 10, lambda: None, httpx.MockTransport(handler))
    with pytest.raises(IngestionError) as failure:
        transport.rpc('binance-smart-chain', 'eth_getLogs', [])
    assert failure.value.code == 'invalid_response'
    assert not isinstance(failure.value, LogQueryUnavailable)
    assert len(calls) == (3 if mutation == 'late_identity' else 1)


def test_a_window_narrowed_on_any_network_widens_again_after_the_difficult_range():
    """A range the service cannot complete (seen on Optimism) is read in smaller windows; later pages widen back to
    the network's window, so one difficult range does not slow the rest of the scan."""
    source = {'id': 'wallet', 'provider': 'infura', 'config': {'network': 'optimism', 'address': A, 'from_block': 0}}
    job = {'plan': plan(source, 100_000)}
    job['plan']['ranges']['token_history'] = [0, 100_000]
    def handler(request):
        rpc = json.loads(request.content)
        low, high = (int(rpc['params'][0][k], 16) for k in ('fromBlock', 'toBlock'))
        if low < 6000 and high - low + 1 > 2500:
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': rpc['id'], 'error': {'code': -32603, 'message': 'service temporarily unavailable'}})
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': rpc['id'], 'result': []})
    transport = ProviderTransport({'api_key': 'synthetic-key-12345'}, 500, lambda: None, httpx.MockTransport(handler), log_batch_size=1)
    cursor, spans = {'block': 0, 'span': 10_000}, []
    for _ in range(20):
        result = page(source, job, {'name': 'token_history', 'cursor': cursor}, transport)
        cursor = result.cursor
        spans.append(cursor['span'])
        if result.done:
            break
    assert result.done and spans[:4] == [5000, 2500, 5000, 10_000] and max(spans) == 10_000
