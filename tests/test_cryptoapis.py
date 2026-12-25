"""Crypto APIs mainnet query allowlist, authentication and immutable ingestion."""
import json
import hashlib

import httpx
import pytest

from finsoft.ingestion.cryptoapis_http import API_VERSION
from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.transport import ProviderTransport
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput, ControlInput
from ingestion_fixtures import MemoryCredentials, SyntheticCryptoApis


KEY = 'synthetic-cryptoapis-data-key'
ADDRESS = 'L' + 'a' * 33
MANAGE = '/addresses-historical/manage/litecoin/mainnet'


def transport(handler, budget=10):
    return ProviderTransport({'api_key': KEY}, budget, lambda: '1', httpx.MockTransport(handler))


def envelope(data):
    return {'apiVersion': API_VERSION, 'data': data}


def test_fixed_host_header_authentication_and_exact_numeric_tokens():
    seen = []
    def handle(request):
        seen.append(request)
        assert request.url.host == 'rest.cryptoapis.io' and request.method == 'GET'
        assert request.headers['x-api-key'] == KEY and request.headers['x-api-version'] == API_VERSION
        assert KEY not in str(request.url)
        return httpx.Response(200, content=b'{"apiVersion":"2024-12-12","data":{"items":[{"amount":0.123456789012345678901234567890}]}}',
                              headers={'x-credits-consumed': '583'})
    t = transport(handle)
    data, index = t.cryptoapis(MANAGE, {'limit': 1})
    assert index == 0 and data['items'][0]['amount'] == '0.123456789012345678901234567890'
    assert t.fetches[0].request['response_credits_consumed'] == 583
    assert KEY not in json.dumps(t.fetches[0].request)
    assert len(seen) == 1


def test_known_evm_internal_read_uses_fixed_host_and_offset_only():
    path='/transactions/evm/base/mainnet/0x'+('ab'*32)+'/internal'
    def handle(request):
        assert request.method=='GET' and request.url.path==path
        assert dict(request.url.params)=={'limit':'50','offset':'100'}
        assert request.headers['x-api-key']==KEY and not request.content
        return httpx.Response(200,json=envelope({'items':[],'total':0,'limit':0,'offset':100}))
    t=transport(handle)
    assert t.cryptoapis(path,{'limit':50,'offset':100})[0]['total']==0
    for parameters,address in [({'offset':-1},None),({'offset':True},None),({'startingAfter':'abc'},None),({},ADDRESS)]:
        with pytest.raises(ValueError):t.cryptoapis(path,parameters,index_address=address)
    assert len(t.fetches)==1


def test_recent_evm_token_page_is_read_only_and_uses_public_address_cursor():
    path='/addresses-latest/evm/base/mainnet/0x'+('ab'*20)+'/tokens-transfers'
    def handle(request):
        assert request.method=='GET' and request.url.host=='rest.cryptoapis.io'
        assert request.url.path==path and not request.content
        assert dict(request.url.params)=={'limit':'10','sortingOrder':'ascending','startingAfter':'cmV0YWluZWQvK2N1cnNvcg=='}
        assert request.headers['x-api-key']==KEY and KEY not in str(request.url)
        return httpx.Response(200, json=envelope({'items':[], 'hasMore':False, 'limit':10}))
    t=transport(handle)
    assert t.cryptoapis(path,{'limit':10,'sortingOrder':'ascending','startingAfter':'cmV0YWluZWQvK2N1cnNvcg=='})[0]['hasMore'] is False
    assert t.fetches[0].request['path']==path and KEY not in json.dumps(t.fetches[0].request)


@pytest.mark.parametrize('suffix,parameters,address', [
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {'offset':0}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {'fromTimestamp':0}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {'startingAfter':'abc&api_key=bad'}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {'startingAfter':'a'*257}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {'startingAfter':True}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {'limit':51}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {'sortingOrder':'descending'}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers', {}, ADDRESS),
    ('base/sepolia/0x'+('ab'*20)+'/tokens-transfers', {}, None),
    ('base/mainnet/0x'+('ab'*19)+'/tokens-transfers', {}, None),
    ('base/mainnet/0x'+('ab'*20)+'/tokens-transfers/../broadcast', {}, None),
    ('base/mainnet/xpub'+('a'*107)+'/tokens-transfers', {}, None),
])
def test_recent_evm_route_rejects_window_overrides_writes_keys_and_invalid_addresses(suffix, parameters, address):
    t=transport(lambda request:pytest.fail('Invalid read must not reach the provider'))
    with pytest.raises(ValueError):
        t.cryptoapis('/addresses-latest/evm/'+suffix, parameters, index_address=address)
    assert not t.fetches


def test_index_registration_only_sends_one_public_address_and_preserves_201():
    def handle(request):
        assert request.method == 'POST' and request.url.path == MANAGE
        assert json.loads(request.content) == {'data': {'item': {'address': ADDRESS}}}
        return httpx.Response(201, json=envelope({'item': {'address': ADDRESS, 'syncStatus': 'syncing'}}))
    t = transport(handle)
    data, index = t.cryptoapis(MANAGE, index_address=ADDRESS)
    assert data['item']['syncStatus'] == 'syncing'
    assert t.fetches[index].status == 201


@pytest.mark.parametrize('path,parameters,address', [
    ('https://other.invalid/path', {}, None),
    ('/transactions/broadcast', {}, None),
    ('/addresses-historical/manage/litecoin/testnet', {}, ADDRESS),
    (MANAGE, {'callbackUrl': 'https://other.invalid'}, ADDRESS),
    (MANAGE, {}, ADDRESS + '/../../etc'),
    (MANAGE, {'limit': 51}, None),
    (MANAGE, {'limit': True}, None),
    (MANAGE, {'startingAfter': 'https://other.invalid'}, None),
    (MANAGE, {'api_key': KEY}, None),
    ('/addresses-latest/utxo/litecoin/mainnet/' + ADDRESS + '/balance', {}, ADDRESS),
])
def test_unsupported_routes_and_parameters_never_send_request(path, parameters, address):
    t = transport(lambda request: pytest.fail('No request should be made'))
    with pytest.raises(ValueError):
        t.cryptoapis(path, parameters, index_address=address)
    assert not t.fetches


@pytest.mark.parametrize('status,code', [(401, 'cryptoapis_access'), (403, 'cryptoapis_access'), (402, 'cryptoapis_credits')])
def test_access_and_credit_errors_hold_with_raw_evidence(status, code):
    t = transport(lambda request: httpx.Response(status, json={'error': {'message': 'provider error'}}))
    with pytest.raises(IngestionError) as result:
        t.cryptoapis(MANAGE)
    assert result.value.code == code and t.fetches[0].status == status
    assert t.fetches[0].body


def test_secret_echo_is_discarded_and_never_becomes_raw_evidence():
    t = transport(lambda request: httpx.Response(403, json={'error': {'message': KEY}}))
    with pytest.raises(IngestionError) as result:
        t.cryptoapis(MANAGE)
    assert result.value.code == 'credential_echo' and t.fetches[0].body == b''


def test_already_registered_after_timeout_does_not_trigger_another_registration():
    t = transport(lambda request: httpx.Response(409, json={'apiVersion': API_VERSION, 'error': {'code': 'already_exists'}}))
    value, index = t.cryptoapis(MANAGE, index_address=ADDRESS)
    assert value['error']['code'] == 'already_exists' and index == 0


def test_wrong_api_version_holds_instead_of_accepting_an_unknown_contract():
    t = transport(lambda request: httpx.Response(200, json={'apiVersion': 'other', 'data': {'items': []}}))
    with pytest.raises(IngestionError) as result:
        t.cryptoapis(MANAGE)
    assert result.value.code == 'api_version'


@pytest.mark.parametrize('route', ['registration', 'history', 'timestamp_history', 'balance', 'esplora', 'blockchair'])
def test_real_extended_public_key_cannot_be_sent_as_an_address(route):
    from embit import bip32
    extended = bip32.HDKey.from_seed(bytes(32)).to_public().to_base58()
    t = transport(lambda request: pytest.fail('An extended public key must stay local'))
    with pytest.raises(ValueError):
        if route == 'registration':
            t.cryptoapis(MANAGE, index_address=extended)
        elif route in ('history', 'timestamp_history', 'balance'):
            prefix = 'addresses-historical' if route != 'balance' else 'addresses-latest'
            suffix = 'transactions/from-timestamp/0' if route == 'timestamp_history' else 'transactions' if route == 'history' else 'balance'
            t.cryptoapis('/' + prefix + '/utxo/litecoin/mainnet/' + extended + '/' + suffix)
        elif route == 'esplora':
            t.public('esplora', '/address/' + extended)
        else:
            t.public('blockchair', '/litecoin/dashboards/address/' + extended)
    assert not t.fetches


def test_genesis_timestamp_history_uses_the_same_fixed_host_and_page_guards():
    seen=[]
    def handle(request):
        seen.append(request)
        assert request.url.host == 'rest.cryptoapis.io'
        assert request.url.path.endswith('/transactions/from-timestamp/0')
        return httpx.Response(200, json=envelope({'items': [], 'hasMore': False}))
    t=transport(handle)
    data,_=t.cryptoapis('/addresses-historical/utxo/litecoin/mainnet/'+ADDRESS+'/transactions/from-timestamp/0', {'limit':1,'sortingOrder':'ascending'})
    assert data['items']==[] and len(seen)==1


@pytest.mark.parametrize('provider', ['cryptoapis', 'utxo', 'blockchair'])
def test_extended_key_is_rejected_in_source_address_field(tmp_path, provider):
    from embit import bip32
    extended = bip32.HDKey.from_seed(bytes(32)).to_public().to_base58()
    service = IngestionService(IngestionRepository(tmp_path / 'app.sqlite'))
    with pytest.raises(ValueError):
        service.create_source(SourceInput(provider=provider, label='Invalid address field',
                              config={'network': 'litecoin', 'address': extended}))


def setup_worker(tmp_path, *, page_size=1, network='litecoin', address=ADDRESS):
    fixture = SyntheticCryptoApis()
    repository = IngestionRepository(tmp_path / 'app.sqlite')
    credentials = MemoryCredentials()
    service = IngestionService(repository, credentials, httpx.MockTransport(fixture.handle))
    source = service.create_source(SourceInput(provider='cryptoapis', label='Synthetic indexed Litecoin',
                                  config={'network': network, 'address': address, 'page_size': page_size}))
    credentials.configure(repository, source)
    job = service.create_job(source['id'], JobInput(request_limit=100))
    return fixture, repository, credentials, service, source, job


def advance(service, repository, job_id, stop_after=30):
    for _ in range(stop_after):
        if repository.job(job_id)['status'] not in ('queued', 'running'):
            return repository.job(job_id)
        service.step(job_id)
    pytest.fail('Synthetic job did not reach a terminal or held state')


def test_full_worker_pages_short_results_and_preserves_exact_raw_history(tmp_path):
    fixture, repository, _, service, source, job = setup_worker(tmp_path)
    finished = advance(service, repository, job['id'])
    assert finished['status'] == 'completed_with_gaps'
    with repository.connection() as db:
        records = db.execute("SELECT record_json FROM records WHERE family='utxo_transaction' ORDER BY external_id").fetchall()
        assert len(records) == 2
        assert all(json.loads(row[0])['outputs'][0]['value']['amount'] == fixture.exact for row in records)
        assert db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 1
        assert all(hashlib.sha256(row[1]).hexdigest() == row[0] for row in db.execute('SELECT sha256,body FROM payloads'))
        assert all('api_key' not in row[0] for row in db.execute('SELECT request_json FROM fetches'))
    assert {row['status'] for row in repository.coverage(source['id'])} == {'fetched_provider_range', 'provided_address_scope_only'}


def test_zcash_transparent_mainnet_history_uses_existing_indexing_guards(tmp_path):
    fixture, repository, _, service, source, job = setup_worker(tmp_path, network='zcash', address='t1'+'a'*33)
    assert advance(service, repository, job['id'])['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 2
    with repository.connection() as db:
        row = json.loads(db.execute("SELECT record_json FROM records WHERE family='utxo_transaction' LIMIT 1").fetchone()[0])
        assert row['outputs'][0]['value']['unit'] == 'ZEC'
    for bad in ('zs'+'a'*33, 't2'+'a'*33, 't1'+'a'*32):
        with pytest.raises(ValueError):
            service.create_source(SourceInput(provider='cryptoapis', label='Invalid transparent scope',
                config={'network':'zcash','address':bad}))


def test_pending_index_pauses_without_creating_an_empty_history_checkpoint(tmp_path):
    fixture, repository, _, service, source, job = setup_worker(tmp_path)
    fixture.ready = False
    held = advance(service, repository, job['id'])
    assert held['status'] == 'paused' and held['error_code'] == 'indexing_pending'
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 0
    assert not repository.checkpoints(source['id']) and not repository.coverage(source['id'])
    assert len(fixture.registered) == 1
    fixture.ready = True
    service.control(job['id'], ControlInput(action='resume'))
    assert advance(service, repository, job['id'])['status'] == 'completed_with_gaps'
    assert len(fixture.registered) == 1


def test_restart_and_incremental_rerun_do_not_duplicate_transactions(tmp_path):
    fixture, repository, credentials, service, source, job = setup_worker(tmp_path)
    for _ in range(5):
        service.step(job['id'])
        if repository.records(source['id'], family='utxo_transaction')['total'] == 1:
            break
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 1
    repository.recover()
    replacement = IngestionService(repository, credentials, httpx.MockTransport(fixture.handle))
    replacement.control(job['id'], ControlInput(action='resume'))
    assert advance(replacement, repository, job['id'])['status'] == 'completed_with_gaps'
    following = replacement.create_job(source['id'], JobInput(mode='incremental', request_limit=100))
    assert advance(replacement, repository, following['id'])['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 2


@pytest.mark.parametrize('flag,error', [('repeat', 'pagination_stalled'), ('wrong_address', 'address_scope'),
                                     ('omit_has_more', 'pagination_shape')])
def test_bad_history_pages_hold_without_advancing_the_cursor(tmp_path, flag, error):
    fixture, repository, _, service, source, job = setup_worker(tmp_path)
    setattr(fixture, flag, True)
    held = advance(service, repository, job['id'])
    assert held['status'] == 'blocked' and held['error_code'] == error
    stream = next(row for row in held['streams'] if row['name'] == 'transactions')
    assert stream['cursor'].get('next') == ('next-page' if flag == 'repeat' else None)
    assert repository.records(source['id'], family='utxo_transaction')['total'] == (1 if flag == 'repeat' else 0)


def test_changed_anchor_holds_last_page_without_committing_it(tmp_path):
    fixture, repository, _, service, source, job = setup_worker(tmp_path)
    for _ in range(5):
        service.step(job['id'])
        if repository.records(source['id'], family='utxo_transaction')['total'] == 1:
            break
    fixture.changed = True
    held = advance(service, repository, job['id'])
    assert held['status'] == 'blocked' and held['error_code'] == 'reorg'
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 1
    assert not repository.checkpoints(source['id'])


def test_lagging_index_does_not_finalize_complete_job(tmp_path):
    fixture, repository, _, service, _, job = setup_worker(tmp_path)
    fixture.index_lag = True
    held = advance(service, repository, job['id'])
    assert held['status'] == 'paused' and held['error_code'] == 'indexing_pending'
    assert next(row for row in held['streams'] if row['name'] == 'state')['status'] != 'completed'


@pytest.mark.parametrize('network,address,unit', [('bitcoin_cash', 'bitcoincash:q' + 'a' * 41, 'BCH'),
                                                ('dash', 'X' + 'a' * 33, 'DASH')])
def test_other_mainnets_keep_address_scope_and_asset_units(tmp_path, network, address, unit):
    fixture, repository, credentials, _, source, job = setup_worker(tmp_path, network=network, address=address)
    def handle(request):
        response = fixture.handle(request)
        if request.url.path.endswith('/transactions') and network == 'bitcoin_cash':
            value = response.json()
            for row in value['data']['items']:
                row['outputs'][0]['addresses'] = [address.removeprefix('bitcoincash:')]
            return httpx.Response(200, json=value)
        return response
    service = IngestionService(repository, credentials, httpx.MockTransport(handle))
    assert advance(service, repository, job['id'])['status'] == 'completed_with_gaps'
    with repository.connection() as db:
        values = [json.loads(row[0]) for row in db.execute("SELECT record_json FROM records WHERE family='utxo_transaction'")]
    assert len(values) == 2 and all(row['outputs'][0]['value']['unit'] == unit for row in values)


def test_a_post_cutoff_transaction_stays_raw_without_entering_the_completed_range(tmp_path):
    fixture, repository, credentials, _, source, job = setup_worker(tmp_path)
    def handle(request):
        response = fixture.handle(request)
        if request.url.path.endswith('/transactions') and request.url.params.get('startingAfter'):
            value = response.json(); value['data']['items'][0]['minedInBlock']['height'] = 99
            return httpx.Response(200, json=value)
        return response
    service = IngestionService(repository, credentials, httpx.MockTransport(handle))
    assert advance(service, repository, job['id'])['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 1
    with repository.connection() as db:
        assert any(('2' * 64).encode() in row[0] for row in db.execute('SELECT body FROM payloads'))


def test_request_budget_pauses_and_resume_keeps_the_index_registration(tmp_path):
    fixture, repository, _, service, source, job = setup_worker(tmp_path)
    with repository.connection(True) as db:
        db.execute('UPDATE jobs SET request_limit=3 WHERE id=?', (job['id'],))
    held = advance(service, repository, job['id'])
    assert held['status'] == 'paused' and held['error_code'] == 'request_budget'
    service.control(job['id'], ControlInput(action='resume', request_limit=100))
    assert advance(service, repository, job['id'])['status'] == 'completed_with_gaps'
    assert len(fixture.registered) == 1
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 2


@pytest.mark.parametrize('status,body', [
    (409, {'error': {'code': 'invalid_data', 'details': [{'attribute': 'blockchain', 'message': 'Possible values: bitcoin, bitcoin-cash'}]}}),
    (500, {'error': {'code': 'unexpected_server_error'}}),
])
def test_statistics_gaps_do_not_discard_successful_balance_observation(tmp_path, status, body):
    fixture, repository, credentials, _, source, job = setup_worker(tmp_path)
    def handle(request):
        if request.url.path.endswith('/statistics'):
            return httpx.Response(status, json={'apiVersion': API_VERSION, **body})
        return fixture.handle(request)
    service = IngestionService(repository, credentials, httpx.MockTransport(handle))
    finished = advance(service, repository, job['id'])
    assert finished['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='utxo_balance')['total'] == 1
    assert repository.records(source['id'], family='coverage_gap')['total'] == 1
    assert 'provided_address_scope_statistics_unavailable' in {row['status'] for row in repository.coverage(source['id'])}


@pytest.mark.parametrize('status,body', [
    (403, {'error': {'code': 'invalid_api_key'}}),
    (409, {'error': {'code': 'invalid_data', 'details': [{'attribute': 'address'}]}}),
])
def test_statistics_access_or_address_errors_still_hold_the_job(tmp_path, status, body):
    fixture, repository, credentials, _, source, job = setup_worker(tmp_path)
    def handle(request):
        if request.url.path.endswith('/statistics'):
            return httpx.Response(status, json={'apiVersion': API_VERSION, **body})
        return fixture.handle(request)
    service = IngestionService(repository, credentials, httpx.MockTransport(handle))
    finished = advance(service, repository, job['id'])
    assert finished['status'] == 'blocked'
    assert repository.records(source['id'], family='utxo_balance')['total'] == 1
    assert not repository.records(source['id'], family='coverage_gap')['total']


def test_empty_provider_history_is_not_certified_as_complete_or_checkpointed(tmp_path):
    fixture, repository, credentials, _, source, job = setup_worker(tmp_path)
    def handle(request):
        if request.url.path.endswith('/transactions'):
            return httpx.Response(200, json=envelope({'items': [], 'hasMore': False}))
        return fixture.handle(request)
    service = IngestionService(repository, credentials, httpx.MockTransport(handle))
    assert advance(service, repository, job['id'])['status'] == 'completed_with_gaps'
    assert 'empty_provider_history_needs_validation' in {row['status'] for row in repository.coverage(source['id'])}
    assert not repository.checkpoints(source['id'])


@pytest.mark.parametrize('config', [{'network': 'bitcoin', 'address': ADDRESS}, {'network': 'litecoin', 'address': ADDRESS, 'page_size': True},
                                  {'network': 'litecoin', 'address': ADDRESS, 'confirmation_lag': 0},
                                  {'network': 'litecoin', 'address': ADDRESS, 'url': 'https://other.invalid'}])
def test_source_rejects_unsupported_chain_or_unsafe_config(tmp_path, config):
    service = IngestionService(IngestionRepository(tmp_path / 'app.sqlite'))
    with pytest.raises(ValueError):
        service.create_source(SourceInput(provider='cryptoapis', label='Invalid', config=config))


def test_keyless_blockchair_blacklist_is_a_busy_provider_not_a_rejection():
    """Blockchair answers 430 while it blacklists an IP for a burst of keyless requests: the job waits for a later
    round (provider_busy, cursor unchanged) instead of being blocked as a rejected request."""
    calls = []

    def handle(request):
        calls.append(request.url.path)
        return httpx.Response(430, json={'data': None, 'context': {'code': 430}})
    t = ProviderTransport({}, 10, lambda: '1', httpx.MockTransport(handle))
    with pytest.raises(IngestionError) as error:
        t.public('blockchair', '/zcash/dashboards/address/t1' + 'a' * 33)
    assert error.value.code == 'provider_busy' and len(calls) == 3
