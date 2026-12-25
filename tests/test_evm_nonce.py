"""Nonce discovery must recover sender transactions without claiming incoming history."""
from copy import deepcopy
import json

import httpx
import pytest

from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import ControlInput, IngestionService, JobInput, SourceInput
from ingestion_fixtures import MemoryCredentials

OWN, OTHER = '0x' + '11' * 20, '0x' + '22' * 20
TXS = ['0x' + f'{1000 + i:064x}' for i in range(4)]


def block_hash(height):
    return '0x' + f'{height:064x}'


class Archive:
    def __init__(self):
        self.code = '0x'
        self.empty = False
        self.mutation = None
        self.calls = []
        self.anchor_reads = 0
        self.txs = {}
        for index, (height, position) in enumerate([(10, 0), (20, 1), (20, 2)]):
            self.txs[TXS[index]] = {'hash': TXS[index], 'from': OWN, 'to': OTHER,
                'blockNumber': hex(height), 'blockHash': block_hash(height), 'transactionIndex': hex(position),
                'nonce': hex(index), 'chainId': '0x2105', 'value': hex((index + 1) * 10**18),
                'gasPrice': '0x64', 'input': '0x'}
        self.other = {'hash': TXS[3], 'from': OTHER, 'to': OWN, 'nonce': '0x0',
                      'blockNumber': '0x14', 'blockHash': block_hash(20), 'transactionIndex': '0x0',
                      'chainId': '0x2105', 'value': '0x0'}

    def count(self, height):
        return 0 if self.empty or height < 10 else 1 if height < 20 else 3

    def handle(self, request):
        data = json.loads(request.content); method, params = data['method'], data['params']
        self.calls.append(data)
        if method == 'eth_chainId':
            value = '0x2105'
        elif method == 'eth_getCode':
            value = self.code
        elif method == 'eth_getTransactionCount':
            height = int(params[1], 16)
            value = hex(4 if self.mutation == 'nonmonotonic' and height == 12 else self.count(height))
        elif method == 'eth_getBalance':
            value = hex(10**18)
        elif method == 'eth_getBlockByNumber':
            height = 100 if params[0] == 'finalized' else int(params[0], 16)
            rows = ([] if self.empty else [self.txs[TXS[0]]] if height == 10 else
                    [self.other, self.txs[TXS[1]], self.txs[TXS[2]]] if height == 20 else [])
            rows = deepcopy(rows)
            if params[1] and height == 20:
                if self.mutation == 'missing_sender': rows[-1]['from'] = OTHER
                if self.mutation == 'duplicate_nonce': rows[-1]['nonce'] = '0x1'
                if self.mutation == 'wrong_block': rows[-1]['blockHash'] = block_hash(99)
                if self.mutation == 'wrong_chain': rows[-1]['chainId'] = '0x1'
                if self.mutation == 'wrong_index': rows[-1]['transactionIndex'] = '0x0'
                if self.mutation == 'duplicate_hash': rows[-1]['hash'] = rows[-2]['hash']
            value = {'number': hex(height), 'hash': block_hash(height), 'timestamp': hex(1700000000 + height),
                     'transactions': rows if params[1] else [row['hash'] for row in rows]}
            if height == 100:
                self.anchor_reads += 1
                if self.mutation == 'reorg' and self.anchor_reads >= 3:
                    value['hash'] = block_hash(101)
        elif method == 'eth_getTransactionByHash':
            value = self.txs[params[0]]
        elif method == 'eth_getTransactionReceipt':
            tx = self.txs[params[0]]
            value = {'transactionHash': tx['hash'], 'from': OWN, 'to': OTHER,
                     'blockNumber': tx['blockNumber'], 'blockHash': tx['blockHash'], 'logs': [],
                     'status': '0x0' if tx['nonce'] == '0x0' else '0x1',
                     'gasUsed': '0x5208', 'effectiveGasPrice': '0x64', 'l1Fee': '0x3e8'}
        else:
            raise AssertionError('Only bounded read-only archive/proof methods are expected: ' + method)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': data['id'], 'result': value})


def setup(tmp_path, archive=None, start=0, budget=1000):
    archive = archive or Archive(); repo = IngestionRepository(tmp_path / 'input.sqlite')
    keys = MemoryCredentials(); service = IngestionService(repo, keys, httpx.MockTransport(archive.handle))
    source = service.create_source(SourceInput(provider='infura', label='Synthetic Base', config={
        'network': 'base', 'address': OWN, 'from_block': start, 'native_history': 'nonce'}))
    keys.configure(repo, source)
    job = service.create_job(source['id'], JobInput(mode='discover_outgoing', request_limit=budget))
    return service, repo, source, job, archive


def run(service, repo, job, limit=80):
    for _ in range(limit):
        service.step(job['id']); job = repo.job(job['id'])
        if job['status'] not in ('queued', 'running'):
            return job
    raise AssertionError('The bounded synthetic search did not finish or hold')


def test_nonce_search_recovers_failed_and_same_block_sender_transactions_then_verifies_exact_values(tmp_path):
    service, repo, source, job, archive = setup(tmp_path)
    assert [s['name'] for s in job['streams']] == ['nonce_transactions', 'rpc_transactions', 'state']
    result = run(service, repo, job)
    assert result['status'] == 'completed_with_gaps'
    references = repo.latest_values(source['id'], 'evm_transaction_reference')
    assert {r['tx_hash'] for r in references} == set(TXS[:3])
    assert len(repo.latest_values(source['id'], 'evm_transaction_block')) == 3
    assert len([r for r in archive.calls if r['method'] == 'eth_getBlockByNumber' and r['params'][1]]) == 2
    assert set(repo.checkpoints(source['id'])) == {'nonce_transactions'}
    coverage = next(c for c in repo.coverage(source['id']) if c['stream'] == 'nonce_transactions')
    assert coverage['status'] == 'outgoing_nonce_range_only'
    assert not any(r['method'] in ('eth_getLogs','trace_filter','debug_traceTransaction') for r in archive.calls)
    incremental = service.create_job(source['id'], JobInput(mode='incremental'))
    assert incremental['plan']['ranges']['nonce_transactions'] == [36, None]
    assert incremental['plan']['ranges']['rpc_transactions'] == [0, None]


def test_start_boundary_carries_its_nonce_instead_of_claiming_earlier_transactions(tmp_path):
    service, repo, source, job, _ = setup(tmp_path, start=15)
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    assert {r['tx_hash'] for r in repo.latest_values(source['id'],'evm_transaction_reference')} == set(TXS[1:3])
    scope = repo.latest_values(source['id'],'evm_outgoing_nonce_range')[0]
    assert scope['baseline_block'] == 14 and scope['baseline_nonce'] == '1' and scope['through_nonce'] == '3'


def test_zero_nonce_with_positive_balance_does_not_claim_no_incoming_or_token_history(tmp_path):
    archive = Archive(); archive.empty = True
    service, repo, source, job, _ = setup(tmp_path, archive)
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    assert not repo.latest_values(source['id'], 'evm_transaction_reference')
    assert repo.latest_values(source['id'], 'evm_balance')[0]['balance_wei'] == str(10**18)
    assert 'incoming' in repo.latest_values(source['id'], 'evm_outgoing_nonce_range')[0]['scope']


@pytest.mark.parametrize('code,reason', [('0x6000','contract_account_nonce_scope'),
    ('0xef0100' + OTHER[2:],'delegated_account_nonce_scope')])
def test_contract_and_delegated_account_nonces_are_explicit_gaps(tmp_path, code, reason):
    archive = Archive(); archive.code = code
    service, repo, source, job, _ = setup(tmp_path, archive)
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    assert repo.latest_values(source['id'], 'coverage_gap')[0]['reason'] == reason
    assert 'nonce_transactions' not in repo.checkpoints(source['id'])
    assert not repo.latest_values(source['id'], 'evm_transaction_reference')
    assert not any(r['method']=='eth_getBlockByNumber' and r['params'][1] for r in archive.calls)


@pytest.mark.parametrize('mutation,code', [('nonmonotonic','nonce_order'),('missing_sender','nonce_sender_gap'),
    ('duplicate_nonce','nonce_sender_gap'),('wrong_block','nonce_block'),('wrong_chain','nonce_block'),
    ('wrong_index','nonce_block'),('duplicate_hash','nonce_block'),('reorg','reorg')])
def test_inconsistent_nonce_block_or_account_scope_holds_without_advancing_the_failed_page(tmp_path, mutation, code):
    archive = Archive(); archive.mutation = mutation
    service, repo, source, job, _ = setup(tmp_path, archive)
    result = run(service, repo, job)
    assert result['status']=='blocked' and result['error_code']==code
    assert 'nonce_transactions' not in repo.checkpoints(source['id'])
    if mutation in ('nonmonotonic','reorg'):
        assert not repo.latest_values(source['id'],'evm_transaction_reference')
        assert result['streams'][0]['cursor'] == {}
    else:
        assert {r['tx_hash'] for r in repo.latest_values(source['id'],'evm_transaction_reference')} == {TXS[0]}
        assert result['streams'][0]['cursor']['next_nonce'] == '1'
    with repo.connection() as db:
        assert db.execute('SELECT COUNT(*) FROM fetches WHERE job_id=?',(job['id'],)).fetchone()[0] > 2


def test_small_request_budgets_resume_the_same_search_without_duplicate_sender_references(tmp_path):
    service, repo, source, job, _ = setup(tmp_path, budget=10)
    pauses = 0
    for _ in range(150):
        service.step(job['id']); job = repo.job(job['id'])
        if job['status'] == 'paused':
            assert job['error_code'] == 'request_budget'
            pauses += 1
            service.control(job['id'], ControlInput(action='resume', request_limit=10))
        elif job['status'] not in ('queued','running'):
            break
    assert job['status'] == 'completed_with_gaps' and pauses > 0
    assert len(repo.latest_values(source['id'],'evm_transaction_reference')) == 3
    assert len(repo.latest_values(source['id'],'evm_transaction_block')) == 3


def test_outgoing_mode_refuses_non_evm_and_transaction_only_sources(tmp_path):
    service = IngestionService(IngestionRepository(tmp_path / 'other.sqlite'))
    source = service.create_source(SourceInput(provider='tezos',label='Synthetic Tezos wallet',config={'address': 'tz1'+'a'*33}))
    with pytest.raises(ValueError, match='EVM wallet'):
        service.create_job(source['id'],JobInput(mode='discover_outgoing'))


def test_new_lower_sorting_hashes_are_verified_during_an_unfinished_discovery_scan(tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(sys.modules[__name__], 'TXS', [
        '0x'+'dd'*32, '0x'+'11'*32, '0x'+'aa'*32, '0x'+'ee'*32])
    service, repo, source, job, _ = setup(tmp_path)
    early_proof = False
    for _ in range(80):
        service.step(job['id']); job = repo.job(job['id'])
        if (repo.latest_values(source['id'],'evm_transaction_block')
                and job['streams'][0]['status'] != 'completed'):
            early_proof = True
            assert job['streams'][1]['status'] != 'completed'
        if job['status'] not in ('queued','running'):
            break
    assert job['status'] == 'completed_with_gaps' and early_proof
    assert len(repo.latest_values(source['id'],'evm_transaction_block')) == 3


def test_a_routine_catch_up_reads_the_details_of_the_transactions_it_finds(tmp_path):
    """A nonce search only names a transaction. The scheduled catch-up reads its details in the same job, and
    leaves indexed transactions, which already describe themselves, to an explicit verification."""
    class WithLogs(Archive):
        def handle(self, request):
            data = json.loads(request.content)
            if data['method'] != 'eth_getLogs':
                return super().handle(request)
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': data['id'], 'result': []})
    service, repo, source, _, _ = setup(tmp_path, WithLogs())
    service.control(repo.jobs(source['id'])[0]['id'], ControlInput(action='cancel'))
    job = service.create_job(source['id'], JobInput(mode='routine', request_limit=1000))
    assert 'rpc_transactions' in [s['name'] for s in job['streams']] and 'state' not in [s['name'] for s in job['streams']]
    assert job['plan']['references_only'] is True
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    assert {r['hash'] for r in repo.latest_values(source['id'], 'evm_transaction')} == set(TXS[:3])
    assert len(repo.latest_values(source['id'], 'evm_receipt')) == 3
    with repo.connection(True) as db:                      # an indexed transaction without its proof
        db.execute("""INSERT INTO records SELECT 'ix', source_id, 'evm_index_transaction', 'ix', 'f', '{}', observed_at, fetch_id,
                      job_id, ?, 50 FROM records LIMIT 1""", (TXS[3],))
    assert repo.verification_candidates(source['id'], 0, 100, '', True) == []
    assert repo.verification_candidates(source['id'], 0, 100, '') == [TXS[3]]
