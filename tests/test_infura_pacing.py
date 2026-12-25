"""Send-time pacing, cross-wallet credit sharing and atomic split-page recovery."""
from copy import deepcopy
import json
from types import SimpleNamespace

import httpx
import pytest

from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.service import ControlInput
from finsoft.ingestion.transport import ProviderTransport
from test_evm_token_history import setup, group, run


@pytest.fixture(autouse=True)
def pace_at_200(monkeypatch):
    """These checks were written for a 200 credit/s schedule; the mechanism is the same at any rate."""
    import finsoft.ingestion.service as service_module
    monkeypatch.setattr(service_module, 'INFURA_CREDITS_PER_SECOND', 200)


class Clock:
    def __init__(self):
        self.now = 0.0
        self.waits = []
        self.interrupted = False

    def is_set(self):
        return False

    def wait(self, delay):
        self.waits.append(delay)
        self.now += delay
        return self.interrupted


def paced(service, monkeypatch):
    import finsoft.ingestion.service as module
    clock = Clock()
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    service.stop_event, service.synthetic = clock, False
    return clock


def test_real_service_configuration_stays_under_a_mock_500_credit_rolling_window(tmp_path, monkeypatch):
    repo, service, first, second, archive = setup(tmp_path)
    clock = paced(service, monkeypatch)
    sends = []

    def limited(request):
        call = json.loads(request.content)
        assert isinstance(call, dict), 'An expensive array must not burst into this provider'
        # Independent provider fixture, rather than reusing the scheduler's weights.
        cost = {'eth_chainId': 5, 'eth_getLogs': 255}.get(call['method'], 80)
        sends.append((clock.now, cost))
        assert sum(c for at, c in sends if clock.now - at < 1) <= 500
        return archive.handle(request)

    service.http_transport = httpx.MockTransport(limited)
    current = run(service, repo, group(service, first, second))
    assert current['status'] == 'completed_with_gaps'
    assert len(repo.latest_values(first['id'], 'evm_log')) == 3
    assert len(repo.latest_values(first['id'], 'evm_transaction_block')) == 3
    assert len(sends) > 20
    with repo.connection() as db:
        metadata = [json.loads(row[0]) for row in db.execute('SELECT request_json FROM fetches')]
    assert all(row.get('method') != 'eth_getLogs_batch' for row in metadata)
    assert any(row.get('method') == 'eth_getLogs' for row in metadata)


def test_different_wallet_networks_share_one_key_and_public_override_is_independent(tmp_path, monkeypatch):
    _, service, first, second, _ = setup(tmp_path)
    clock = paced(service, monkeypatch)
    service._throttle(first, {'provider': 'infura', 'network': 'ethereum', 'method': 'eth_getLogs'})
    service._throttle(second, {'provider': 'evm_public', 'network': 'monad', 'method': 'eth_getBlockByNumber'})
    public_at = clock.now
    service._throttle(second, {'provider': 'infura', 'network': 'base', 'method': 'eth_getBlockByNumber'})
    assert public_at < 1.275 and clock.now == pytest.approx(1.275)
    service._throttle(first, {'provider': 'infura', 'network': 'solana', 'method': 'getBalance'})
    assert clock.waits[-1] == pytest.approx(0.4)
    service._throttle(first, {'provider': 'infura', 'network': 'ethereum', 'method': 'eth_chainId'})
    assert clock.waits[-1] == pytest.approx(0.8)
    independent = {**first, 'credential_id': 'a-separate-local-credential'}
    service._throttle(independent, {'provider': 'infura', 'network': 'base', 'method': 'eth_getLogs'})
    assert clock.waits[-1] == 0


def test_second_read_failure_preserves_attempts_but_no_partial_records_or_cursor(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    job = group(service, first, second)
    service.step(job['id'])
    before = repo.job(job['id'])
    count_before = repo.records(first['id'])['total']
    log_calls = []

    def fails(request):
        value = json.loads(request.content)
        assert isinstance(value, dict)
        if value['method'] == 'eth_getLogs':
            log_calls.append(value)
            if len(log_calls) > 1:
                return httpx.Response(429, json={'error': 'Too Many Requests'})
        return archive.handle(request)

    service.http_transport = httpx.MockTransport(fails)
    service.step(job['id'])
    held = repo.job(job['id'])
    assert held['error_code'] == 'provider_busy'
    assert len(log_calls) == 4  # First success and three attempts of the second read.
    assert [row['cursor'] for row in held['streams']] == [row['cursor'] for row in before['streams']]
    assert repo.records(first['id'])['total'] == count_before
    with repo.connection() as db:
        assert db.execute('SELECT count(*) FROM fetches WHERE job_id=? AND http_status=429', (job['id'],)).fetchone()[0] == 3
    service.http_transport = httpx.MockTransport(archive.handle)
    service.control(job['id'], ControlInput(action='resume', request_limit=1000))
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    assert len(repo.latest_values(first['id'], 'evm_log')) == 3


def test_split_reads_reaching_request_budget_leave_the_whole_page_uncommitted(tmp_path):
    repo, service, first, second, _ = setup(tmp_path)
    job = group(service, first, second)
    service.step(job['id'])
    before = deepcopy(repo.job(job['id']))
    with repo.connection(True) as db:
        db.execute('UPDATE jobs SET request_limit=? WHERE id=?', (before['requests_used'] + 3, job['id']))
    service.step(job['id'])
    held = repo.job(job['id'])
    assert held['error_code'] == 'request_budget'
    assert held['requests_used'] == before['requests_used'] + 3
    assert not repo.latest_values(first['id'], 'evm_log')
    assert [row['cursor'] for row in held['streams']] == [row['cursor'] for row in before['streams']]


def test_retry_waits_again_and_uses_distinct_response_fetch_indices(tmp_path, monkeypatch):
    _, service, first, _, _ = setup(tmp_path)
    clock = paced(service, monkeypatch)
    sent = []
    def handle(request):
        value = json.loads(request.content)
        sent.append((clock.now, value))
        return httpx.Response(429, json={'error': 'busy'}) if len(sent) == 1 else httpx.Response(
            200, json={'jsonrpc': '2.0', 'id': value['id'], 'result': []})
    transport = ProviderTransport({'api_key': 'a1'*16}, 10, lambda: '1', httpx.MockTransport(handle),
        lambda metadata: service._throttle(first, metadata), log_batch_size=1)
    query = {'fromBlock': '0x0', 'toBlock': '0x1', 'topics': ['0x'+'11'*32, '0x'+'22'*32]}
    assert transport.rpc_logs_batch('ethereum', [query, query]) == [([], 1), ([], 2)]
    assert [at for at, _ in sent] == pytest.approx([0, 1.275, 2.55])
    assert len(transport.fetches) == 3


def test_stop_interrupts_credit_wait_before_another_send(tmp_path, monkeypatch):
    _, service, first, _, _ = setup(tmp_path)
    clock = paced(service, monkeypatch)
    metadata = {'provider': 'infura', 'network': 'ethereum', 'method': 'eth_getLogs'}
    service._throttle(first, metadata)
    deadline = dict(service.next_credit_send)
    clock.interrupted = True
    with pytest.raises(IngestionError) as error:
        service._throttle(first, metadata)
    assert error.value.code == 'app_stopping'
    assert service.next_credit_send == deadline


def test_numbered_rpc_rate_error_retries_are_bounded_without_accepting_a_partial_result():
    seen = []
    def handle(request):
        value = json.loads(request.content)
        seen.append(value)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': value['id'],
            'error': {'code': -32005, 'message': 'Too Many Requests'}})
    transport = ProviderTransport({'api_key': 'a1'*16}, 10, lambda: '1', httpx.MockTransport(handle), log_batch_size=1)
    query = {'fromBlock': '0x0', 'toBlock': '0x1', 'topics': ['0x'+'11'*32, '0x'+'22'*32]}
    with pytest.raises(IngestionError) as error:
        transport.rpc_logs_batch('ethereum', [query])
    assert error.value.code == 'provider_busy' and len(seen) == 3


@pytest.mark.parametrize('http_status', [200, 429])
def test_actual_rate_rejections_reduce_the_shared_schedule_then_resume_complete_pages(tmp_path, monkeypatch, http_status):
    repo, service, first, second, archive = setup(tmp_path)
    clock = paced(service, monkeypatch)
    charged, rejected = [], []
    def limited(request):
        call = json.loads(request.content)
        cost = {'eth_chainId': 5, 'eth_getLogs': 255}.get(call['method'], 80)
        if sum(c for at, c in charged if clock.now - at < 1) + cost > 300:
            rejected.append(clock.now)
            error = {'code': -32005, 'message': 'Too Many Requests'}
            return httpx.Response(http_status, json=error if http_status == 429 else
                {'jsonrpc': '2.0', 'id': call['id'], 'error': error})
        charged.append((clock.now, cost))
        return archive.handle(request)
    service.http_transport = httpx.MockTransport(limited)
    current = run(service, repo, group(service, first, second))
    assert rejected and current['status'] == 'completed_with_gaps'
    assert len(repo.latest_values(first['id'], 'evm_log')) == 3
    with repo.connection() as db:
        attempts = [json.loads(row[0]) for row in db.execute('SELECT request_json FROM fetches')]
    pacing = [row['local_pacing'] for row in attempts]
    assert all(25 <= row['credits_per_second'] <= 200 for row in pacing)
    assert any(row['credits_per_second'] < 200 and row['wait_seconds'] >= 5 for row in pacing)
    assert all('api_key' not in row and 'Authorization' not in row for row in attempts)


def test_persistent_rate_rejections_are_bounded_and_every_attempt_keeps_its_schedule(tmp_path, monkeypatch):
    repo, service, first, second, _ = setup(tmp_path)
    clock = paced(service, monkeypatch)
    sent = []
    def busy(request):
        sent.append(clock.now)
        return httpx.Response(429, json={'code': -32005, 'message': 'Too Many Requests'})
    service.http_transport = httpx.MockTransport(busy)
    job = group(service, first, second)
    service.step(job['id'])
    held = repo.job(job['id'])
    assert held['error_code'] == 'provider_busy' and len(sent) == 3
    with repo.connection() as db:
        schedules = [json.loads(row[0])['local_pacing'] for row in db.execute('SELECT request_json FROM fetches')]
    assert [row['credits_per_second'] for row in schedules] == [200, 100, 50]
    assert sent[1] - sent[0] >= 5 and sent[2] - sent[1] >= 5
    assert all(row['cursor'] == {} for row in held['streams'])


def test_accepted_sends_recover_from_an_isolated_rejection_without_erasing_send_debt(tmp_path, monkeypatch):
    _,service,first,_,_=setup(tmp_path);clock=paced(service,monkeypatch);seen=[]
    def handle(request):
        value=json.loads(request.content);seen.append(clock.now)
        return httpx.Response(429,json={'code':-32005,'message':'Too Many Requests'}) if len(seen)==1 else httpx.Response(
            200,json={'jsonrpc':'2.0','id':value['id'],'result':{'number':'0x1'}})
    transport=ProviderTransport({'api_key':'a1'*16},50,lambda:'1',httpx.MockTransport(handle),
        lambda metadata:service._throttle(first,metadata),feedback=lambda metadata,outcome:service._rate_feedback(first,metadata,outcome))
    for _ in range(20):transport.rpc('ethereum','eth_getBlockByNumber',['0x1',False])
    assert service.credit_rates[first['credential_id']]==200
    rates=[f.request['local_pacing']['credits_per_second'] for f in transport.fetches]
    assert rates[:3]==[200,100,105] and max(rates)<=200
    assert seen[1]-seen[0]>=5
    for i in range(2,len(seen)):
        assert seen[i]-seen[i-1]>=80/rates[i-1]-1e-8
