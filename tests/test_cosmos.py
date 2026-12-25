"""Synthetic epoch identity, stable search pagination and block membership."""
import base64
import hashlib
import json
import re

from embit.bech32 import Encoding, bech32_encode, convertbits
import httpx
import pytest

from finsoft.ingestion import cosmos
from finsoft.ingestion.public_http import endpoint
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import ControlInput, IngestionService, JobInput, SourceInput

OWN = bech32_encode(Encoding.BECH32, 'cosmos', convertbits(bytes([1])*20, 8, 5))


class Archive:
    def __init__(self):
        self.requests = []; self.flag = None; self.chain = 'cosmoshub-4'; self.catching_up = False
        self.limit, self.later = None, ()

    def row(self, height):
        raw = ('synthetic tx ' + str(height)).encode()
        return {'height': str(height), 'index': 0, 'hash': hashlib.sha256(raw).hexdigest().upper(),
                'tx': base64.b64encode(raw).decode(), 'tx_result': {'code': 0, 'events': []}}

    def handle(self, request):
        self.requests.append(request); params = dict(request.url.params)
        assert request.url.host == 'rpc.' + self.chain + '-archive.citizenweb3.com' and request.method == 'GET'
        if request.url.path == '/status':
            value = {'node_info': {'network': 'cosmoshub-3' if self.flag == 'network' else self.chain,
                                   'other': {'tx_index': 'on'}},
                     'sync_info': {'latest_block_height': '100', 'latest_block_hash': 'F'*64, 'catching_up': self.catching_up}}
        elif request.url.path == '/block':
            h = int(params['height']); encoded = self.row(h)['tx']
            if self.flag == 'membership' and h < 100:
                encoded = base64.b64encode(b'some other tx').decode()
            value = {'block_id': {'hash': 'F'*64 if h == 100 else 'A'*64},
                     'block': {'header': {'chain_id': self.chain, 'height': str(h), 'time': '2020-01-01T00:00:00Z'},
                               'data': {'txs': [encoded]}}}
            if self.chain != 'cosmoshub-4':
                value['block_meta'] = {'block_id': value.pop('block_id'), 'header': value['block']['header']}
        else:
            assert request.url.path == '/tx_search'
            q = json.loads(params['query']); assert "'" + OWN + "'" in q
            low, high = (int(re.search(r'tx\.height' + sign + r'(\d+)', q).group(1)) for sign in ('>=', '<='))
            assert high <= 100
            if self.limit and high - low > self.limit:
                return httpx.Response(400, json={'code': 400, 'message': 'search requires B-A <= ' + str(self.limit)})
            number = int(params['page']); size = int(params['per_page'])
            # Two overlapping search indexes deliberately return identical
            # transactions. They must not produce duplicate source facts.
            all_rows = [self.row(n) for n in (10, 11, 12, *self.later) if low <= n <= high] if q.startswith(('message.sender=', 'transfer.sender=')) else []
            rows = all_rows[(number-1)*size:number*size]
            if self.flag == 'repeated' and number > 1:
                rows = [self.row(10)]
            if self.flag == 'hash' and rows:
                rows[0]['hash'] = 'B'*64
            value = {'txs': rows, 'total_count': str(len(all_rows) + (1 if self.flag == 'total' and number > 1 else 0))}
        return httpx.Response(200, json={'jsonrpc': '2.0', 'result': value})


def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(cosmos, 'PAGE_SIZE', 2)
    archive = Archive(); repository = IngestionRepository(tmp_path/'input.sqlite')
    service = IngestionService(repository, http_transport=httpx.MockTransport(archive.handle))
    source = service.create_source(SourceInput(provider='cosmos', label='Synthetic Cosmos', config={'address': OWN}))
    job = service.create_job(source['id'], JobInput(request_limit=100))
    return archive, repository, service, source, job


def drain(repository, service, job):
    for _ in range(25):
        service.step(job['id']); value = repository.job(job['id'])
        if value['status'] not in ('queued', 'running'):
            return value
    pytest.fail('Expected a bounded completed or held Cosmos job')


def test_epoch_archive_searches_deduplicate_and_keep_unverified_scopes_explicit(tmp_path, monkeypatch):
    archive, repository, service, source, job = setup(tmp_path, monkeypatch)
    result = drain(repository, service, job)
    assert result['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='cosmos_transaction')['total'] == 3
    assert repository.records(source['id'], family='cosmos_block')['total'] == 3
    assert repository.records(source['id'], family='coverage_gap')['total'] == 1
    assert repository.checkpoints(source['id'])['transactions']['range_end'] == '100'
    incremental = service.create_job(source['id'], JobInput(mode='incremental'))
    assert incremental['plan']['ranges']['transactions'][0] == 90
    assert all(not r.content for r in archive.requests)


@pytest.mark.parametrize('flag,code', [('network', 'wrong_network'), ('membership', 'record_identity'),
                                    ('hash', 'record_identity'), ('repeated', 'pagination_stalled'),
                                    ('total', 'pagination_changed')])
def test_wrong_epoch_or_bytes_and_unstable_pages_never_advance_a_checkpoint(tmp_path, monkeypatch, flag, code):
    archive, repository, service, source, job = setup(tmp_path, monkeypatch); archive.flag = flag
    result = drain(repository, service, job)
    assert result['status'] == 'blocked' and result['error_code'] == code
    assert not repository.checkpoints(source['id'])


def test_budget_hold_and_resume_retains_the_last_committed_page(tmp_path, monkeypatch):
    archive, repository, service, source, job = setup(tmp_path, monkeypatch)
    with repository.connection(True) as db:
        db.execute('UPDATE jobs SET request_limit=10 WHERE id=?', (job['id'],))
    result = drain(repository, service, job)
    assert result['status'] == 'paused' and result['error_code'] == 'request_budget'
    assert repository.records(source['id'], family='cosmos_transaction')['total'] == 3
    service.control(job['id'], ControlInput(action='resume', request_limit=100))
    assert drain(repository, service, job)['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='cosmos_transaction')['total'] == 3


def test_no_arbitrary_hosts_broadcasts_or_bad_address_checksums(tmp_path, monkeypatch):
    archive, repository, service, source, job = setup(tmp_path, monkeypatch)
    for chain, path in [('cosmoshub-5', '/status'), ('cosmoshub-4', '/broadcast_tx_commit'),
                        ('../../other', '/block'), ('cosmoshub-4', '/block?url=other')]:
        with pytest.raises(ValueError):
            endpoint('cosmos:'+chain, path, None)
    with pytest.raises(ValueError):
        service.create_source(SourceInput(provider='cosmos', label='Bad checksum', config={'address': 'cosmos1'+'q'*38}))
    assert not archive.requests


def test_retired_epoch_can_pin_a_halted_archive_while_current_epoch_must_be_synced(tmp_path, monkeypatch):
    archive, repository, service, source, job = setup(tmp_path, monkeypatch); archive.catching_up = True
    assert drain(repository, service, job)['error_code'] == 'wrong_network'
    archive.chain = 'cosmoshub-1'
    old = service.create_source(SourceInput(provider='cosmos', label='Retired epoch',
        config={'address': OWN, 'chain_id': archive.chain}))
    old_job = service.create_job(old['id'], JobInput(request_limit=100))
    completed = drain(repository, service, old_job)
    assert completed['status'] == 'completed_with_gaps'
    assert completed['plan']['anchor']['archive_catching_up_flag'] is True


def test_the_live_epoch_is_searched_in_windows_the_archive_accepts(tmp_path, monkeypatch):
    """The archive refuses a search over too many blocks: every window is searched by every key, none is skipped, and a
    cursor saved before windows existed starts over instead of leaving windows unread."""
    monkeypatch.setitem(cosmos.WINDOWS, 'cosmoshub-4', 30)
    archive, repository, service, source, job = setup(tmp_path, monkeypatch)
    archive.limit, archive.later = 30, (31, 60, 61, 95)
    service.step(job['id'])
    with repository.connection(True) as db:
        db.execute("UPDATE job_streams SET cursor_json='{\"key_index\":5,\"page\":1}' WHERE job_id=? AND name='transactions'", (job['id'],))
        db.execute('UPDATE jobs SET request_limit=1000 WHERE id=?', (job['id'],))
    for _ in range(80):
        service.step(job['id'])
        if repository.job(job['id'])['status'] not in ('queued', 'running'):
            break
    assert repository.job(job['id'])['status'] == 'completed_with_gaps'
    assert repository.records(source['id'], family='cosmos_transaction')['total'] == 7
    searched = {re.search(r'>=(\d+) AND tx.height<=(\d+)', json.loads(x.url.params['query'])).groups()
                for x in archive.requests if x.url.path == '/tx_search'}
    assert searched == {('1', '30'), ('31', '60'), ('61', '90'), ('91', '100')}
    assert repository.checkpoints(source['id'])['transactions']['range_end'] == '100'
