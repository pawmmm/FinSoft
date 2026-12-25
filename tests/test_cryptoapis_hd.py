"""Synthetic account scans exercise coverage, privacy, dedup and crash recovery."""
import json

from embit import bip32, networks
import httpx
import pytest

from finsoft.ingestion.domain import streams_for
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import ControlInput, IngestionService, JobInput, SourceInput
from finsoft.ingestion.watch_only import derived_address
from ingestion_fixtures import MemoryCredentials


def config():
    key = bip32.HDKey.from_seed(bytes(range(32))).derive("m/84h/2h/0h").to_public()
    return {'network': 'litecoin', 'xpub': key.to_base58(version=networks.NETWORKS['main']['zpub']),
            'script_type': 'native_segwit', 'address_limit': 25}


class Provider:
    def __init__(self, source_config):
        self.registered, self.requests = set(), []
        self.ready, self.stats, self.repeat, self.changed = True, True, False, False
        self.used = [derived_address(source_config, 0, n) for n in (0, 1)]

    def handle(self, request):
        self.requests.append(request)
        path = request.url.path
        if path.startswith('/blocks/'):
            height = int(path.split('/')[-2]) if '/height/' in path else 100
            data = {'item': {'height': height, 'hash': 'f'*64 if self.changed and height == 94 else f'{height:064x}'}}
        elif '/manage/' in path:
            if request.method == 'POST':
                address = json.loads(request.content)['data']['item']['address']
                self.registered.add(address)
                data = {'item': {'address': address}}
            else:
                # Respect provider page size independently of the adapter.
                offset = int(request.url.params.get('startingAfter', '0'))
                addresses = sorted(self.registered)[offset:offset+50]
                data = {'items': [{'address': a, 'blockchain': 'litecoin', 'network': 'mainnet',
                                   'isActive': True, 'syncStatus': 'completed' if self.ready else 'syncing'} for a in addresses],
                        'hasMore': offset + 50 < len(self.registered), 'nextStartingAfter': str(offset + 50)}
        else:
            address = path.split('/')[5]
            if path.endswith('/balance'):
                data = {'item': {'confirmedBalance': {'amount': '0', 'unit': 'LTC'}}}
            elif path.endswith('/statistics'):
                if not self.stats:
                    return httpx.Response(409, json={'apiVersion': '2024-12-12', 'error': {
                        'code': 'invalid_data', 'details': [{'attribute': 'blockchain'}]}})
                data = {'item': {'address': address, 'blockHeight': 100,
                                 'transactionCounts': {'incoming': int(address in self.used), 'outgoing': 0}}}
            else:
                # One identical transaction touches two derived addresses. It is
                # separate address evidence, but only one transaction identity.
                row = {'hash': '1'*64, 'minedInBlock': {'height': 90, 'hash': 'a'*64}, 'inputs': [],
                       'outputs': [{'addresses': self.used, 'value': {'amount': '0.12345678901234567890', 'unit': 'LTC'}}]}
                data = {'items': [row] if address in self.used else [], 'hasMore': self.repeat and address in self.used,
                        'nextStartingAfter': 'page-' + str(len(self.requests))}
        return httpx.Response(200, json={'apiVersion': '2024-12-12', 'data': data})


def setup(tmp_path, **overrides):
    repository = IngestionRepository(tmp_path / 'app.sqlite')
    credentials = MemoryCredentials()
    source_config = {**config(), **overrides}
    provider = Provider(source_config)
    service = IngestionService(repository, credentials, httpx.MockTransport(provider.handle))
    source = service.create_source(SourceInput(provider='cryptoapis', label='Synthetic local HD', config=source_config))
    credentials.configure(repository, source)
    job = service.create_job(source['id'], JobInput(request_limit=5000))
    return repository, service, provider, source, job


def finish(repository, service, job, steps=1000):
    for _ in range(steps):
        current = repository.job(job['id'])
        if current['status'] not in ('queued', 'running'):
            return current
        service.step(job['id'])
    pytest.fail('Account scan did not reach a terminal or held state')


def test_receive_change_discovery_deduplicates_shared_tx_and_keeps_keys_off_wire(tmp_path):
    repository, service, provider, source, job = setup(tmp_path)
    assert streams_for(source) == ['addresses']
    current = finish(repository, service, job)
    assert current['status'] == 'completed_with_gaps'
    assert len(provider.registered) == 42  # two used then twenty unused receive; twenty change
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 1
    assert repository.records(source['id'], family='utxo_transaction_address')['total'] == 2
    assert repository.records(source['id'], family='utxo_balance')['total'] == 42
    assert repository.coverage(source['id'])[0]['status'] == 'derived_receive_change_gap_limit'
    assert not repository.checkpoints(source['id'])
    with repository.connection() as db:
        requests = '\n'.join(row[0] for row in db.execute('SELECT request_json FROM fetches'))
        assert source['config']['xpub'] not in requests
        assert all(len(json.loads(r.content)['data']['item']['address']) < 90 for r in provider.requests if r.method == 'POST')
        assert all(source['config']['xpub'] not in str(r.url) + r.content.decode() for r in provider.requests)
    again = service.create_job(source['id'], JobInput(mode='incremental', request_limit=5000))
    assert finish(repository, service, again)['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='utxo_transaction')['total'] == 1


def test_unknown_empty_history_and_zero_balance_do_not_count_as_discovery_gap(tmp_path):
    repository, service, provider, source, job = setup(tmp_path, address_limit=20)
    provider.used = []
    provider.stats = False
    current = finish(repository, service, job)
    assert current['status'] == 'completed_with_gaps' and len(provider.registered) == 40
    cursor = current['streams'][0]['cursor']
    assert cursor['unknown_empty'] == 40 and cursor['unused'] == 0
    assert cursor['statistics_gaps'] == 40
    assert repository.coverage(source['id'])[0]['status'] == 'derived_scan_limit_reached'
    assert not repository.checkpoints(source['id'])


def test_pending_index_and_process_restart_preserve_child_derivation_cursor(tmp_path):
    repository, service, provider, source, job = setup(tmp_path)
    provider.ready = False
    held = finish(repository, service, job)
    assert held['status'] == 'paused' and held['error_code'] == 'indexing_pending'
    assert held['streams'][0]['cursor']['index'] == 0
    assert len(provider.registered) == 1 and not repository.checkpoints(source['id'])
    repository.recover()
    provider.ready = True
    replacement = IngestionService(repository, service.credentials, httpx.MockTransport(provider.handle))
    replacement.control(job['id'], ControlInput(action='resume'))
    assert finish(repository, replacement, job)['status'] == 'completed_with_gaps'
    assert len(provider.registered) == 42


@pytest.mark.parametrize('flag,error', [('repeat', 'pagination_stalled'), ('changed', 'reorg')])
def test_repeated_history_or_reorg_holds_the_same_child_without_skipping(tmp_path, flag, error):
    repository, service, provider, source, job = setup(tmp_path)
    service.step(job['id'])  # pin the original block before simulating a reorg
    setattr(provider, flag, True)
    held = finish(repository, service, job)
    assert held['status'] == 'blocked' and held['error_code'] == error
    assert held['streams'][0]['cursor']['index'] == 0
    assert not repository.coverage(source['id'])


def test_request_budget_mid_child_resumes_without_registering_again(tmp_path):
    repository, service, provider, source, job = setup(tmp_path)
    with repository.connection(True) as db:
        db.execute('UPDATE jobs SET request_limit=4 WHERE id=?', (job['id'],))
    held = finish(repository, service, job)
    assert held['status'] == 'paused' and held['error_code'] == 'request_budget'
    assert held['streams'][0]['cursor']['child_cursor']['registered'] is True
    service.control(job['id'], ControlInput(action='resume', request_limit=5000))
    assert finish(repository, service, job)['status'] == 'completed_with_gaps'
    assert len([r for r in provider.requests if r.method == 'POST']) == 42


@pytest.mark.parametrize('prime_limit', [None, 25])
def test_priming_indexes_only_bounded_receive_change_prefix_and_preserves_private_key(tmp_path, prime_limit):
    repository, service, provider, source, job = setup(tmp_path, prime_gap=True, prime_limit=prime_limit)
    provider.ready = False
    held = finish(repository, service, job)
    assert held['status'] == 'paused' and held['error_code'] == 'indexing_pending'
    assert len(provider.registered) == 2*(prime_limit or 20)
    cursor = held['streams'][0]['cursor']
    assert cursor['prime_complete'] and cursor.get('index', 0) == 0
    assert repository.records(source['id'], family='utxo_derived_address')['total'] == 0
    assert repository.records(source['id'], family='utxo_derivation_reference')['total'] == 2*(prime_limit or 20)
    assert not repository.coverage(source['id'])
    assert all(source['config']['xpub'] not in str(r.url) + r.content.decode() for r in provider.requests)
    provider.ready = True
    service.control(job['id'], ControlInput(action='resume', request_limit=5000))
    assert finish(repository, service, job)['status'] == 'completed_with_gaps'
    assert len(provider.registered) == max(42,2*(prime_limit or 20))
    assert len([r for r in provider.requests if r.method == 'POST']) == max(42,2*(prime_limit or 20))


@pytest.mark.parametrize('network,version,policy,prefix', [
    ('bitcoin_cash', 'xpub', 'legacy', 'bitcoincash:'),
    ('litecoin', 'Mtub', 'nested_segwit', 'M'),
])
def test_bch_and_litecoin_nested_keys_register_only_the_local_child(tmp_path, network, version, policy, prefix):
    key = bip32.HDKey.from_seed(bytes(range(32))).derive('m/44h/145h/0h').to_public()
    encoded = key.to_base58(version=bytes.fromhex('01b26ef6') if version == 'Mtub' else networks.NETWORKS['main'][version])
    repository, service, provider, source, job = setup(tmp_path, network=network, xpub=encoded, script_type=policy)
    for _ in range(2):
        service.step(job['id'])
    address = next(iter(provider.registered))
    assert address.startswith(prefix) and address == derived_address(source['config'], 0, 0)
    assert source['config']['xpub'] not in ''.join(str(r.url) + r.content.decode() for r in provider.requests)


@pytest.mark.parametrize('changes', [
    {'address': 'L'+'a'*33}, {'network': 'dash'}, {'script_type': 'nested_segwit'},
    {'address_limit': 19}, {'gap_limit': 30, 'address_limit': 20},
    {'prime_limit': 30, 'address_limit': 25},
])
def test_invalid_or_ambiguous_account_source_is_rejected(tmp_path, changes):
    repository = IngestionRepository(tmp_path / 'app.sqlite')
    service = IngestionService(repository)
    with pytest.raises(ValueError):
        service.create_source(SourceInput(provider='cryptoapis', label='Invalid HD', config={**config(), **changes}))
