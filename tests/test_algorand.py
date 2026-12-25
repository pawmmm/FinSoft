"""Synthetic archival Algorand pagination, account closes, rewards and raw units."""
import base64
import hashlib
import json

import httpx
import pytest

from finsoft.ingestion.algorand import GENESIS_HASH, GENESIS_ID
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import ControlInput, IngestionService, JobInput, SourceInput


def public_address(byte):
    key = bytes([byte]) * 32
    return base64.b32encode(key + hashlib.new('sha512_256', key).digest()[-4:]).decode().rstrip('=')


OWN, OTHER = public_address(1), public_address(2)


class Indexer:
    def __init__(self):
        self.requests = []; self.repeat = False; self.wrong_network = False; self.wrong_round = False; self.changed = False; self.tail_tx = False

    def handle(self, request):
        self.requests.append(request)
        path = request.url.path; params = dict(request.url.params)
        assert request.url.host == 'mainnet-idx.4160.nodely.dev' and request.method == 'GET'
        if path == '/health':
            value = {'db-available': True, 'is-migrating': False, 'round': 100}
        elif path.startswith('/v2/blocks/'):
            height = int(path.rsplit('/', 1)[-1]); identity = bytes([9 if self.changed else 1])*32
            value = {'round': height, 'genesis-hash': GENESIS_HASH, 'genesis-id': 'testnet-v1.0' if self.wrong_network else GENESIS_ID,
                     'previous-block-hash': base64.b64encode(identity).decode()}
        elif path.endswith('/transactions'):
            if int(params.get('min-round', '0')) >= 100:
                tail = [{'id':'T'*52,'sender':OTHER,'fee':1000,'confirmed-round':100,'round-time':1700000100,
                         'tx-type':'pay','payment-transaction':{'receiver':OWN,'amount':777}}] if self.tail_tx else []
                return httpx.Response(200, json={'transactions': tail, 'current-round': 100})
            second = bool(params.get('next'))
            tx = {'id': ('A' if not second or self.repeat else 'B')*52, 'sender': OTHER, 'fee': 1000,
                  'confirmed-round': 95 if not second or self.repeat else 96, 'round-time': 1700000000,
                  'tx-type': 'pay', 'payment-transaction': {'receiver': OWN, 'amount': 18446744073709551615}}
            value = {'transactions': [tx], 'current-round': 100}
            if not second or self.repeat:
                value['next-token'] = 'next-page' if not second else 'different-page'
        else:
            assert params == {'include-all': 'true'}
            value = {'current-round': 100, 'account': {'address': OWN, 'round': 101 if self.wrong_round else 100,
                     'amount': 101, 'amount-without-pending-rewards': 100, 'pending-rewards': 1, 'min-balance': 100000}}
        return httpx.Response(200, json=value)


def setup(tmp_path):
    provider = Indexer(); repository = IngestionRepository(tmp_path / 'ingestion.sqlite')
    service = IngestionService(repository, http_transport=httpx.MockTransport(provider.handle))
    source = service.create_source(SourceInput(provider='algorand', label='Synthetic Algorand', config={'address': OWN}))
    job = service.create_job(source['id'], JobInput(request_limit=100))
    return provider, repository, service, source, job


def drain(repository, service, job):
    for _ in range(20):
        service.step(job['id']); value = repository.job(job['id'])
        if value['status'] not in ('queued', 'running'):
            return value
    pytest.fail('Expected a bounded completed or held job')


def test_archival_history_round_scoping_and_uint64_precision(tmp_path):
    provider, repository, service, source, job = setup(tmp_path)
    result = drain(repository, service, job)
    assert result['status'] == 'completed_with_gaps'
    assert result['plan']['anchor']['block_number'] == 99
    assert repository.records(source['id'], family='algorand_transaction')['total'] == 2
    assert repository.records(source['id'], family='algorand_account')['total'] == 1
    assert repository.records(source['id'], family='algorand_state_tail')['total'] == 1
    assert repository.checkpoints(source['id'])['transactions']['range_end'] == '99'
    with repository.connection() as db:
        raw = db.execute("SELECT record_json FROM records WHERE family='algorand_transaction' LIMIT 1").fetchone()[0]
        assert '18446744073709551615' in raw
    incremental = service.create_job(source['id'], JobInput(mode='incremental'))
    assert incremental['plan']['ranges']['transactions'][0] == 89
    assert all('api_key' not in str(r.url) and not r.content for r in provider.requests)


@pytest.mark.parametrize('flag,code', [('wrong_network','wrong_network'),('repeat','pagination_stalled'),('wrong_round','state_round_mismatch')])
def test_wrong_chain_repeated_page_or_unpinned_state_keeps_gap_explicit(tmp_path, flag, code):
    provider, repository, service, source, job = setup(tmp_path)
    setattr(provider, flag, True)
    result = drain(repository, service, job)
    assert result['status'] == 'blocked' and result['error_code'] == code
    if flag == 'wrong_network':
        assert repository.records(source['id'])['total'] == 0
    elif flag == 'repeat':
        assert repository.records(source['id'], family='algorand_transaction')['total'] == 1
    else:
        assert repository.records(source['id'], family='algorand_account')['total'] == 0


def test_bad_address_checksum_is_rejected_before_any_provider_call(tmp_path):
    provider, repository, service, source, job = setup(tmp_path)
    with pytest.raises(ValueError):
        service.create_source(SourceInput(provider='algorand', label='Bad checksum', config={'address': 'A'*58}))
    assert not provider.requests


def test_current_observation_tail_is_fetched_without_rewinding_or_ignoring_a_new_receipt(tmp_path):
    provider, repository, service, source, job = setup(tmp_path); provider.tail_tx=True
    assert drain(repository, service, job)['status']=='completed_with_gaps'
    assert repository.records(source['id'],family='algorand_transaction')['total']==3
    with repository.connection() as db:
        tail=json.loads(db.execute("SELECT record_json FROM records WHERE family='algorand_state_tail'").fetchone()[0])
    assert tail['min_round']==100 and tail['max_round']==100 and tail['transaction_ids']==['T'*52]
    assert all('round' not in r.url.params for r in provider.requests if r.url.path.endswith(OWN))


def test_budget_hold_between_current_state_and_tail_proof_never_claims_a_verified_balance(tmp_path):
    provider, repository, service, source, job = setup(tmp_path)
    with repository.connection(True) as db:
        db.execute('UPDATE jobs SET request_limit=10 WHERE id=?',(job['id'],))
    held=drain(repository,service,job)
    assert held['status']=='paused' and held['error_code']=='request_budget'
    assert repository.records(source['id'],family='algorand_account')['total']==1
    assert repository.records(source['id'],family='algorand_state_tail')['total']==0
    service.control(job['id'],ControlInput(action='resume',request_limit=100))
    assert drain(repository,service,job)['status']=='completed_with_gaps'
    assert repository.records(source['id'],family='algorand_account')['total']==1
    assert repository.records(source['id'],family='algorand_state_tail')['total']==1
