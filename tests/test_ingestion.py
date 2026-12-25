import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import httpx
import pytest

from finsoft.api import create_app
from finsoft.ingestion.__main__ import backup
from finsoft.ingestion.domain import Fetch, IngestionError, Page, Record
from finsoft.ingestion.repository import IngestionRepository, initialize
from finsoft.ingestion.service import ControlInput, IngestionService, JobInput, SourceInput
from finsoft.ingestion.transport import ProviderTransport
from ingestion_fixtures import ADDRESS, TX, FAILED_TX, MemoryCredentials, SyntheticProvider
from finsoft.security.secrets import memory_secrets

LOCAL = ("127.0.0.1", 50000)


@pytest.fixture
def ingestion(tmp_path):
    repository = IngestionRepository(tmp_path/'ingestion.sqlite')
    credentials, provider = MemoryCredentials(), SyntheticProvider()
    service = IngestionService(repository, credentials, httpx.MockTransport(provider.handle))
    return repository, service, credentials, provider


def source(ingestion, provider='infura', native='disabled', network='ethereum'):
    repository, service, credentials, _ = ingestion
    config = {
        'network': network, 'address': ADDRESS, 'from_block': 10, 'native_history': native}
    result = service.create_source(SourceInput(label='Synthetic source', provider=provider, config=config))
    credentials.configure(repository, result)
    return result


def drain(service, job_id, steps=200):
    for _ in range(steps):
        job = service.repository.job(job_id)
        if job['status'] not in ('queued', 'running'):
            return job
        service.step(job_id)
    pytest.fail('Job did not reach a bounded terminal/paused state')


def count(repository, family):
    with repository.connection() as db:
        return db.execute('SELECT count(*) FROM records WHERE family=?', (family,)).fetchone()[0]


def test_exclusive_initialization_schema_guard_and_backup(tmp_path):
    path = tmp_path/'new.sqlite'
    initialize(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        initialize(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert path.stat().st_mode & 0o077 == 0
    unrelated = tmp_path/'unrelated.sqlite'
    with sqlite3.connect(unrelated) as db:
        db.execute('CREATE TABLE untouched (v TEXT)')
    original = unrelated.read_bytes()
    with pytest.raises(ValueError):
        IngestionRepository(unrelated)
    assert unrelated.read_bytes() == original
    target = tmp_path/'backup.sqlite'
    backup(path, target)
    with pytest.raises(FileExistsError):
        backup(path, target)
    assert IngestionRepository(target).sources() == []


def test_raw_bytes_and_cursor_commit_atomically_and_immutable(ingestion):
    repository, service, _, _ = ingestion
    item = source(ingestion)
    job = service.create_job(item['id'], JobInput())
    payload = b'{"amount":0.123456789012345678901,"basis":null}'
    fetch = Fetch({'method': 'synthetic'}, payload, 200)
    valid = Record('synthetic', 'stable-id', {'amount': '0.123456789012345678901', 'basis': None}, 0)
    invalid = Record('synthetic', 'bad-id', {}, 2)
    with pytest.raises(IndexError):
        repository.save_page(job['id'], 'ledgers', Page([valid, invalid], {'next': 'after'}), [fetch])
    assert repository.records(item['id'])['total'] == 0
    assert repository.job(job['id'])['streams'][0]['cursor'] == {}
    with repository.connection() as db:
        assert db.execute('SELECT count(*) FROM payloads').fetchone()[0] == 0
    repository.save_page(job['id'], 'ledgers', Page([valid, valid], {'next': 'after'}), [fetch])
    assert repository.records(item['id'])['total'] == 1
    assert repository.payload(hashlib.sha256(payload).hexdigest())['body'] == payload
    with repository.connection(True) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE records SET record_json='{}'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute('DELETE FROM payloads')


def test_missing_credentials_make_no_provider_call_and_do_not_invent_empty_coverage(ingestion):
    repository, service, _, provider = ingestion
    item = service.create_source(SourceInput(label='Awaiting key', provider='infura', config={'network': 'ethereum', 'address': ADDRESS, 'from_block': 10, 'native_history': 'disabled'}))
    job = drain(service, service.create_job(item['id'], JobInput())['id'])
    assert job['status'] == 'blocked' and job['error_code'] == 'credentials_missing'
    assert provider.calls == []
    assert repository.coverage(item['id']) == [] and repository.records(item['id'])['total'] == 0


@pytest.mark.parametrize('native,network', [('disabled','ethereum'), ('traces','ethereum'), ('blocks','ethereum'), ('blocks','base')])
def test_infura_pinned_ranges_receipts_failed_gas_and_exact_integer_state(ingestion, native, network):
    repository, service, _, provider = ingestion
    item = source(ingestion, 'infura', native, network)
    job = drain(service, service.create_job(item['id'], JobInput())['id'])
    assert job['status'] == 'completed', job
    assert count(repository, 'evm_log') == 1  # Self-transfer appears in both filters.
    assert count(repository, 'evm_receipt') == (1 if native == 'disabled' else 2)
    assert count(repository, 'evm_balance') == 1
    with repository.connection() as db:
        balance = json.loads(db.execute("SELECT record_json FROM records WHERE family='evm_balance'").fetchone()[0])
        receipt = json.loads(db.execute("SELECT record_json FROM records WHERE family='evm_receipt' AND tx_hash=?", (TX if native == 'disabled' else FAILED_TX,)).fetchone()[0])
    assert balance['balance_wei'] == str(2**200+1)
    assert receipt['status'] == ('0x1' if native == 'disabled' else '0x0')
    assert receipt['gasUsed'] == '0x5208'
    if network == 'base':
        assert receipt['l1Fee'] == '0x2'
    assert count(repository, 'evm_trace') == (1 if native == 'traces' else 0)
    assert count(repository, 'evm_transaction') == (1 if native == 'blocks' else 0)
    assert all(r['status'] == 'fetched_provider_range' for r in repository.coverage(item['id']))
    assert 'lots' not in [r[0] for r in sqlite3.connect(repository.path).execute("SELECT name FROM sqlite_schema WHERE type='table'")]


def test_adaptive_log_ranges_request_budget_resume_and_restart(ingestion):
    repository, service, _, provider = ingestion
    item = source(ingestion, 'infura'); provider.log_limit = True
    job = drain(service, service.create_job(item['id'], JobInput(request_limit=10))['id'])
    assert job['status'] == 'paused' and job['error_code'] == 'request_budget'
    cursor = job['streams'][0]['cursor']
    assert cursor.get('block', 10) == 10 and repository.checkpoints(item['id']) == {}
    service.control(job['id'], ControlInput(action='resume', request_limit=100))
    repository.recover()  # Simulated application restart; every saved page remains available.
    assert drain(service, job['id'])['status'] == 'completed'
    assert count(repository, 'evm_log') == 1


def test_missing_receipt_blocks_only_dependent_stream_and_reorg_holds_prior_coverage(ingestion):
    repository, service, _, provider = ingestion
    item = source(ingestion, 'infura'); provider.missing_receipt = True
    job = drain(service, service.create_job(item['id'], JobInput())['id'])
    assert job['error_code'] == 'receipt_missing'
    assert count(repository, 'evm_log') == 1 and count(repository, 'evm_receipt') == 0
    provider.missing_receipt = False
    service.control(job['id'], ControlInput(action='resume'))
    assert drain(service, job['id'])['status'] == 'completed'
    provider.changed = True; provider.height = 13
    second = drain(service, service.create_job(item['id'], JobInput(mode='incremental'))['id'])
    assert second['error_code'] == 'reorg'
    assert repository.checkpoints(item['id']) == {}
    assert all(row['status'] == 'needs_reorg_review' for row in repository.coverage(item['id']))
    with pytest.raises(IngestionError):
        service.control(second['id'], ControlInput(action='resume'))


def test_api_local_request_capability_validation_and_provenance(tmp_path):
    credentials, provider = MemoryCredentials(), SyntheticProvider()
    app = create_app(tmp_path, ingestion_database=tmp_path/'jobs.sqlite',
                     credentials=credentials, http_transport=httpx.MockTransport(provider.handle), run_worker=False,
                     secrets=memory_secrets())
    with TestClient(app, client=LOCAL) as client:
        token = client.get('/api/v1/session').json()['token']
        headers = {'origin': 'http://testserver', 'x-finsoft-token': token}
        body = {'label': 'Synthetic API account', 'provider': 'infura',
                'config': {'network': 'ethereum', 'address': ADDRESS, 'from_block': 10, 'native_history': 'disabled'}}
        assert client.post('/api/v1/ingestion/sources', json=body).status_code == 403
        assert client.post('/api/v1/ingestion/sources', json=body, headers={**headers, 'origin': 'https://evil.example'}).status_code == 403
        assert client.post('/api/v1/ingestion/sources', json=body, headers={**headers, 'sec-fetch-site': 'cross-site'}).status_code == 403
        invalid = client.post('/api/v1/ingestion/sources', json={**body, 'api_secret': 'DO_NOT_ECHO_THIS_SECRET'}, headers=headers)
        assert invalid.status_code == 422 and 'DO_NOT_ECHO_THIS_SECRET' not in invalid.text
        item = client.post('/api/v1/ingestion/sources', json=body, headers=headers).json()
        credentials.configure(app.state.ingestion.repository, item)
        job = client.post(f'/api/v1/ingestion/sources/{item["id"]}/jobs', json={}, headers=headers).json()
        assert drain(app.state.ingestion, job['id'])['status'] == 'completed'
        page = client.get(f'/api/v1/ingestion/sources/{item["id"]}/records').json()
        detail = client.get('/api/v1/ingestion/records/'+page['items'][0]['id']).json()
        raw = client.get('/api/v1/ingestion/payloads/'+detail['payload_sha256'])
        assert hashlib.sha256(raw.content).hexdigest() == detail['payload_sha256']
        assert 'attachment' in raw.headers['content-disposition']
        assert 'API-Key' not in detail['request_json'] and 'nonce' not in detail['request_json']
        assert client.get('/api/v1/ingestion/sources/missing').status_code == 404
        assert client.get('/api/v1/ingestion/sources/'+item['id']+'/records?page=0').status_code == 422


def test_one_worker_per_database_and_interrupted_running_job_recovery(ingestion):
    repository, service, credentials, provider = ingestion
    second = IngestionService(repository, credentials, httpx.MockTransport(provider.handle))
    try:
        service.start(); second.start()
        assert service.worker_status == 'running' and second.worker_status == 'another_process'
    finally:
        service.stop(); second.stop()
    item = source(ingestion)
    job = service.create_job(item['id'], JobInput())
    with repository.connection(True) as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    repository.recover()
    assert repository.job(job['id'])['status'] == 'paused'


def test_infura_optional_basic_secret_stays_out_of_evidence(ingestion):
    repository, service, credentials, provider = ingestion
    item = source(ingestion, 'infura')
    credentials.values[item['credential_id']]['api_secret'] = 'synthetic-infura-api-secret'
    job = drain(service, service.create_job(item['id'], JobInput())['id'])
    assert job['status'] == 'completed'
    assert all(request.headers.get('authorization', '').startswith('Basic ') for request in provider.calls)
    auth = provider.calls[0].headers['authorization']
    assert auth.encode() not in repository.path.read_bytes()
    assert credentials.values[item['credential_id']]['api_secret'].encode() not in repository.path.read_bytes()


def test_block_change_during_page_prevents_its_cursor_and_records_commit(ingestion):
    repository, service, _, provider = ingestion
    item = source(ingestion, 'infura')
    job = service.create_job(item['id'], JobInput())
    service.step(job['id'])
    original = provider.handle
    def reorg_after_logs(request):
        result = original(request)
        if json.loads(request.content)['method'] == 'eth_getLogs':
            provider.changed = True
        return result
    service.http_transport = httpx.MockTransport(reorg_after_logs)
    service.step(job['id'])
    saved = repository.job(job['id'])
    assert saved['error_code'] == 'reorg' and saved['streams'][0]['cursor'] == {}
    assert repository.records(item['id'])['total'] == 0


def test_backup_includes_committed_wal_and_preserves_destination_guard(ingestion, tmp_path):
    repository, _, _, _ = ingestion
    with sqlite3.connect(repository.path) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute("INSERT INTO owners VALUES('wal-owner','Synthetic WAL owner','unknown','2026-10-27')")
        writer.commit()
        target = tmp_path/'wal-backup.sqlite'
        backup(repository.path, target)
        assert sqlite3.connect(target).execute('SELECT id FROM owners').fetchone()[0] == 'wal-owner'
        assert target.stat().st_mode & 0o077 == 0


def test_trace_paging_does_not_assume_provider_honors_requested_page_size(ingestion):
    repository, service, _, provider = ingestion
    item = source(ingestion, 'infura', 'traces')
    original = provider.handle
    def capped(request):
        result = original(request)
        payload = json.loads(request.content)
        if payload['method'] != 'trace_filter':
            return result
        offset = payload['params'][0]['after']
        # Provider returns one row per page even though count=1000 was requested.
        rows = [{'transactionHash': FAILED_TX, 'blockNumber': 11, 'blockHash': '0x'+f'{11:064x}',
                 'traceAddress': [offset], 'action': {'from': ADDRESS, 'to': ADDRESS, 'value': '0x1'}}] if offset < 2 else []
        return httpx.Response(200, json={'jsonrpc':'2.0','id':payload['id'],'result':rows})
    service.http_transport = httpx.MockTransport(capped)
    job = drain(service, service.create_job(item['id'], JobInput())['id'])
    assert job['status'] == 'completed' and count(repository, 'evm_trace') == 2


def test_a_pinned_block_the_node_does_not_have_yet_is_asked_again_not_taken_for_a_reorg(ingestion):
    """A gateway node that lags answers ``null``: asked again, then held as temporary, with coverage and checkpoints
    kept. The job goes on from its page when resumed."""
    repository, service, _, provider = ingestion
    item = source(ingestion)
    assert drain(service, service.create_job(item['id'], JobInput())['id'])['status'] == 'completed'
    provider.height = 13
    kept = repository.checkpoints(item['id'])
    missing = {'left': 2}
    def lagging(request):
        body = json.loads(request.content)
        if body['method'] == 'eth_getBlockByNumber' and body['params'][0] != 'finalized' and missing['left']:
            missing['left'] -= 1
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': None})
        return provider.handle(request)
    service.http_transport = httpx.MockTransport(lagging)
    assert drain(service, service.create_job(item['id'], JobInput(mode='routine'))['id'])['status'] == 'completed'   # asked again
    missing['left'] = 10 ** 6
    held = drain(service, service.create_job(item['id'], JobInput(mode='routine'))['id'])
    assert held['status'] == 'blocked' and held['error_code'] == 'provider_busy'
    assert repository.checkpoints(item['id']) and kept.keys() == repository.checkpoints(item['id']).keys()
    assert all(row['status'] != 'needs_reorg_review' for row in repository.coverage(item['id']))
    missing['left'] = 0
    service.control(held['id'], ControlInput(action='resume'))
    assert drain(service, held['id'])['status'] == 'completed'


def test_a_stopped_search_steps_aside_for_the_routine_sync_and_goes_on_after_it(ingestion):
    repository, service, _, provider = ingestion
    item = source(ingestion)
    search = service.create_job(item['id'], JobInput(mode='discover_tokens'))
    with pytest.raises(IngestionError):                       # queued or running: the wallet waits for it
        service.create_job(item['id'], JobInput(mode='routine'))
    with repository.connection(True) as db:
        db.execute("UPDATE jobs SET status='blocked', error_code='provider_busy' WHERE id=?", (search['id'],))
        db.execute("UPDATE job_streams SET cursor_json=? WHERE job_id=? AND name='token_history'", ('{"block":11,"span":5}', search['id']))
    with pytest.raises(IngestionError):                       # only a routine sync goes ahead of it
        service.create_job(item['id'], JobInput(mode='verify'))
    routine = service.create_job(item['id'], JobInput(mode='routine'))
    aside = repository.job(search['id'])
    assert aside['status'] == 'held' and aside['error_code'] == 'provider_busy'
    with pytest.raises(IngestionError) as failure:            # one open job per wallet
        service.control(search['id'], ControlInput(action='resume'))
    assert failure.value.code == 'job_exists' and repository.job(search['id'])['status'] == 'held'
    assert drain(service, routine['id'])['status'] == 'completed'
    assert service.control(search['id'], ControlInput(action='resume'))['status'] == 'queued'
    assert repository.job(search['id'])['streams'][0]['cursor'] == {'block': 11, 'span': 5}


def test_a_transaction_still_in_the_mempool_does_not_stop_an_index_read():
    from finsoft.ingestion.evm_index import records_for
    item = {'config': {'network': 'ethereum'}}
    mined = {'hash': TX, 'block_number': 11, 'result': 'success'}
    waiting = {'hash': FAILED_TX, 'block_number': None, 'result': 'pending'}
    assert [r.tx_hash for r in records_for([waiting, mined], item, 'indexed_transactions', 0, 0, 12, 'blockscout', '')] == [TX]
    with pytest.raises(IngestionError):                       # no height and no reason: still not accepted
        records_for([{**waiting, 'result': 'success'}], item, 'indexed_transactions', 0, 0, 12, 'blockscout', '')
