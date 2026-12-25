"""Frozen multi-wallet event scans, independent proofs and resumable coverage."""
from copy import deepcopy
import json

import httpx
import pytest
from pydantic import ValidationError

from finsoft.ingestion.domain import IngestionError, Record
from finsoft.ingestion.evm_token_history import WETH9, DEPOSIT
from finsoft.ingestion.providers import TRANSFER
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import ControlInput, IngestionService, JobInput, SourceInput
from finsoft.ingestion.transport import ProviderTransport
from ingestion_fixtures import MemoryCredentials

A, B, OTHER = ['0x' + byte * 20 for byte in ('11', '22', '33')]
TOKEN = '0x' + 'aa' * 20
TX1, TX2, TX3 = '0x' + 'ff' * 32, '0x' + '00' * 31 + '01', '0x' + '77' * 32


def topic(address):
    return '0x' + '0' * 24 + address[2:]


def block_hash(height):
    return '0x' + format(height, '064x')


def log(tx, height, topics, data=None, address=TOKEN, index=0):
    return {'address': address, 'topics': topics, 'data': data if data is not None else '0x' + format(2**256 - 1, '064x'),
        'removed': False, 'transactionHash': tx, 'blockHash': block_hash(height),
        'blockNumber': hex(height), 'logIndex': hex(index), 'transactionIndex': '0x0'}


class Archive:
    def __init__(self):
        self.height = 100000
        self.logs = [log(TX1, 3000, [TRANSFER, topic(A), topic(B)]),
                     log(TX2, 55000, [TRANSFER, topic(OTHER), topic(B)]),
                     log(TX3, 6000, [DEPOSIT, topic(B)], '0x' + format(7, '064x'), WETH9)]
        self.calls, self.proved = [], []
        self.max_span, self.mutation, self.changed = 10000, None, False

    def rpc(self, call):
        method, params = call['method'], call['params']
        self.calls.append((method, deepcopy(params)))
        if method == 'eth_chainId':
            result = '0x1'
        elif method == 'eth_getBlockByNumber':
            height = self.height if params[0] == 'finalized' else int(params[0], 16)
            result = {'number': hex(height), 'hash': block_hash(height), 'timestamp': '0x65000000',
                      'transactions': list(dict.fromkeys(row['transactionHash'] for row in self.logs if int(row['blockNumber'], 16) == height))}
            if self.changed and height == self.height and any(name == 'eth_getLogs' for name, _ in self.calls):
                result['hash'] = '0x' + 'ee' * 32
        elif method == 'eth_getLogs':
            query = params[0]
            low, high = int(query['fromBlock'], 16), int(query['toBlock'], 16)
            if high - low + 1 > self.max_span:
                return {'jsonrpc': '2.0', 'id': call['id'], 'error': {'code': -32005, 'message': 'query returned too many results'}}
            def match(row):
                if not low <= int(row['blockNumber'], 16) <= high:
                    return False
                if query.get('address') and row['address'] != query['address']:
                    return False
                for index, wanted in enumerate(query['topics']):
                    if wanted is None:
                        continue
                    if index >= len(row['topics']) or row['topics'][index] not in (wanted if isinstance(wanted, list) else [wanted]):
                        return False
                return True
            result = [deepcopy(row) for row in self.logs if match(row)]
            if result and self.mutation:
                row = result[0]
                if self.mutation == 'removed': row['removed'] = True
                elif self.mutation == 'missing_removed': row.pop('removed')
                elif self.mutation == 'shape': row['data'] = '0x01'
                elif self.mutation == 'outside': row['topics'][len(query['topics']) - 1] = topic(OTHER)
                elif self.mutation == 'height': row['blockNumber'] = hex(high + 1)
                elif self.mutation == 'conflict' and len(query['topics']) == 3: row['data'] = '0x' + '00' * 32
        elif method in ('eth_getTransactionByHash', 'eth_getTransactionReceipt'):
            tx = params[0]
            row = next(row for row in self.logs if row['transactionHash'] == tx)
            result = {'from': OTHER, 'to': row['address'], 'blockNumber': row['blockNumber'],
                      'blockHash': row['blockHash'], 'transactionIndex': '0x0'}
            if method == 'eth_getTransactionByHash':
                result.update(hash=tx, value='0x0', chainId='0x1')
                self.proved.append(tx)
            else:
                result.update(transactionHash=tx, status='0x1', gasUsed='0x5208', effectiveGasPrice='0x1',
                              logs=[row for row in self.logs if row['transactionHash'] == tx])
        else:
            raise AssertionError(method)
        return {'jsonrpc': '2.0', 'id': call['id'], 'result': result}

    def handle(self, request):
        payload = json.loads(request.content)
        # Deliberately reverse batch responses to exercise ID matching.
        response = list(reversed([self.rpc(call) for call in payload])) if isinstance(payload, list) else self.rpc(payload)
        return httpx.Response(200, json=response)


def setup(tmp_path, archive=None):
    archive = archive or Archive()
    repo = IngestionRepository(tmp_path / 'ingestion.sqlite')
    credentials = MemoryCredentials()
    service = IngestionService(repo, credentials, httpx.MockTransport(archive.handle))
    first = service.create_source(SourceInput(provider='infura', label='Wallet A', config={'network': 'ethereum', 'address': A}))
    credentials.configure(repo, first)
    second = service.create_source(SourceInput(provider='infura', label='Wallet B', credential_id=first['credential_id'],
        config={'network': 'ethereum', 'address': B}))
    return repo, service, first, second, archive


def run(service, repo, job):
    for _ in range(50):
        service.step(job['id'])
        current = repo.job(job['id'])
        if current['status'] not in ('queued', 'running'):
            return current
    raise AssertionError('Synthetic token history did not terminate')


def group(service, first, second, **options):
    return service.create_job(first['id'], JobInput(mode='discover_tokens', request_limit=1000,
        token_source_ids=[second['id'], first['id']], **options))


def test_grouped_zero_outgoing_wallets_discover_both_sides_once_and_stream_later_lower_hashes(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    job = group(service, first, second)
    current = run(service, repo, job)
    assert current['status'] == 'completed_with_gaps'
    assert len(repo.latest_values(first['id'], 'evm_log')) == 3
    assert repo.latest_values(first['id'], 'evm_log')[0]['data'] == '0x' + format(2**256 - 1, '064x')
    assert sorted(archive.proved) == sorted([TX1, TX2, TX3])
    assert archive.proved.index(TX1) < archive.proved.index(TX2)  # Lower hash discovered later still proves.
    assert len(repo.latest_values(first['id'], 'evm_transaction_block')) == 3
    assert not any(name in ('eth_getTransactionCount', 'eth_getBalance') for name, _ in archive.calls)
    queries = [params[0] for name, params in archive.calls if name == 'eth_getLogs']
    assert all(topic(A) in query['topics'][-1] and topic(B) in query['topics'][-1] for query in queries)
    assert max(int(q['toBlock'], 16) - int(q['fromBlock'], 16) for q in queries) <= 9999
    assert {row['id'] for row in repo.jobs(second['id'])} == {job['id']}
    assert repo.source(second['id'])['latest_job_status'] == current['status']
    assert any(row['status'] == 'token_transfer_event_range_only' for row in repo.coverage(second['id']))
    scope = repo.latest_values(first['id'], 'evm_token_history_range')[0]
    assert len(scope['wallets']) == 2 and scope['range_start'] == 0 and scope['range_end'] == archive.height
    assert 'other token standards' in scope['scope'].lower()


def test_event_caps_retry_a_smaller_same_start_without_accepting_partial_batch(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    archive.max_span = 5000
    job = group(service, first, second)
    service.step(job['id']); service.step(job['id'])
    stream = repo.job(job['id'])['streams'][0]
    assert stream['cursor'] == {'block': 0, 'span': 5000} and stream['new_records'] == 0
    assert not repo.checkpoints(first['id'])
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    assert len(repo.latest_values(first['id'], 'evm_log')) == 3


@pytest.mark.parametrize('mutation,code', [('removed', 'removed_log'), ('missing_removed', 'removed_log'),
    ('shape', 'log_filter'), ('outside', 'log_filter'), ('height', 'log_range'), ('conflict', 'log_conflict')])
def test_bad_or_conflicting_results_preserve_raw_bytes_without_advancing(tmp_path, mutation, code):
    repo, service, first, second, archive = setup(tmp_path)
    archive.mutation = mutation
    current = run(service, repo, group(service, first, second))
    assert current['status'] == 'blocked' and current['error_code'] == code
    assert current['streams'][0]['cursor'] == {}
    assert not repo.latest_values(first['id'], 'evm_log') and not repo.checkpoints(first['id'])
    with repo.connection() as db:
        assert db.execute('SELECT COUNT(*) FROM payloads').fetchone()[0] >= 3


def test_reorg_after_log_reads_does_not_commit_or_checkpoint_the_page(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    archive.changed = True
    current = run(service, repo, group(service, first, second))
    assert current['status'] == 'blocked' and current['error_code'] == 'reorg'
    assert not repo.latest_values(first['id'], 'evm_log') and not repo.checkpoints(first['id'])


def test_standard_indexed_nft_transfer_keeps_its_token_id_and_empty_data(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    archive.logs.append(log(TX1, 3000, [TRANSFER, topic(A), topic(B), '0x' + format(2**255 + 9, '064x')], '0x', index=1))
    assert run(service, repo, group(service, first, second))['status'] == 'completed_with_gaps'
    nfts = [row for row in repo.latest_values(first['id'], 'evm_log') if len(row['topics']) == 4]
    assert len(nfts) == 1 and nfts[0]['data'] == '0x' and int(nfts[0]['topics'][3], 16) == 2**255 + 9


def test_empty_standard_event_range_is_a_scoped_checkpoint_without_a_zero_balance_claim(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    archive.logs = []
    assert run(service, repo, group(service, first, second))['status'] == 'completed_with_gaps'
    assert not repo.latest_values(first['id'], 'evm_log') and not repo.latest_values(first['id'], 'evm_balance')
    assert set(repo.checkpoints(first['id'])) == {'token_history'}
    assert len(repo.latest_values(first['id'], 'evm_token_history_range')[0]['wallets']) == 2


def test_a_busy_secondary_prevents_group_creation_and_cross_network_members_are_rejected(tmp_path):
    repo, service, first, second, _ = setup(tmp_path)
    busy = service.create_job(second['id'], JobInput(mode='verify_tokens'))
    with pytest.raises(IngestionError): group(service, first, second)
    repo.control(busy['id'], 'cancel')
    third = service.create_source(SourceInput(provider='infura', label='Other mainnet', credential_id=first['credential_id'],
        config={'network': 'base', 'address': OTHER}))
    with pytest.raises(ValueError, match='share'): group(service, first, third)


def test_incremental_scope_is_exact_and_a_new_member_or_explicit_rescan_restarts_from_source_start(tmp_path):
    repo, service, first, second, _ = setup(tmp_path)
    assert run(service, repo, group(service, first, second))['status'] == 'completed_with_gaps'
    repeat = group(service, first, second)
    assert repeat['plan']['ranges']['token_history'] == [100000 - 64, None]
    assert repeat['plan']['ranges']['rpc_transactions'] == [0, None]
    repo.control(repeat['id'], 'cancel')
    rescan = group(service, first, second, token_rescan=True)
    assert rescan['plan']['ranges']['token_history'] == [0, None]
    repo.control(rescan['id'], 'cancel')
    single = service.create_job(first['id'], JobInput(mode='discover_tokens'))
    assert single['plan']['ranges']['token_history'] == [0, None]


def test_a_wallet_followed_going_forward_starts_its_first_discovery_at_a_block_then_continues_from_its_checkpoint(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    job = service.create_job(second['id'], JobInput(mode='discover_tokens', request_limit=1000, token_from_block=50000))
    assert job['plan']['ranges']['token_history'] == [50000, None]
    assert job['plan']['ranges']['rpc_transactions'] == [50000, None]
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    found = {row['transactionHash'] for row in repo.latest_values(second['id'], 'evm_log')}
    assert found == {TX2}                                 # the receipt at block 3000 and the deposit at 6000 are before it
    assert all(int(q['fromBlock'], 16) >= 50000 for name, params in archive.calls if name == 'eth_getLogs' for q in params)
    later = service.create_job(second['id'], JobInput(mode='discover_tokens'))
    assert later['plan']['ranges']['token_history'] == [100000 - 64, None]
    repo.control(later['id'], 'cancel')
    with pytest.raises(ValidationError): JobInput(mode='routine', token_from_block=1)


def test_budget_pause_and_restart_keep_the_wallet_plan_and_existing_bytes(tmp_path):
    repo, service, first, second, _ = setup(tmp_path)
    job = service.create_job(first['id'], JobInput(mode='discover_tokens', request_limit=10, token_source_ids=[first['id'], second['id']]))
    current = run(service, repo, job)
    assert current['status'] == 'paused' and current['error_code'] == 'request_budget'
    original = current['plan']['token_wallets']
    service.create_source(SourceInput(provider='infura', label='Added later', credential_id=first['credential_id'],
        config={'network': 'ethereum', 'address': OTHER}))
    repo.recover(); repo.control(job['id'], 'resume', 1000)
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    assert repo.job(job['id'])['plan']['token_wallets'] == original
    assert len(repo.latest_values(first['id'], 'evm_log')) == 3


@pytest.mark.parametrize('query', [
    {'fromBlock': '0x0', 'toBlock': '0x1', 'topics': [TRANSFER]},
    {'fromBlock': '0x0', 'toBlock': '0x1', 'topics': [None, [topic(A)]]},
    {'fromBlock': '0x0', 'toBlock': '0x1', 'topics': [TRANSFER, [topic(A)] * 129]},
    {'fromBlock': '0x0', 'toBlock': '0x2710', 'topics': [TRANSFER, [topic(A)]]},
])
def test_transport_rejects_broad_or_unbounded_group_log_queries_before_io(query):
    transport = ProviderTransport({}, 10, lambda: '')
    with pytest.raises(ValueError): transport.rpc_logs_batch('ethereum', [query])
    assert not transport.fetches


def test_token_options_cannot_silently_change_another_mode():
    with pytest.raises(ValidationError): JobInput(mode='verify', token_rescan=True)
    with pytest.raises(ValidationError): JobInput(mode='verify_tokens', token_source_ids=['a' * 36])


@pytest.mark.parametrize('code,message', [(-32602, 'exceed maximum block range 5000'),
    (-32614, 'eth_getLogs is limited to a 1,000 range')])
def test_observed_provider_range_errors_require_smaller_log_windows_only(code, message):
    reply = {'jsonrpc': '2.0', 'id': 1, 'error': {'code': code, 'message': message}}
    with pytest.raises(IngestionError) as failure:
        ProviderTransport._rpc_result(reply, 1, 'eth_getLogs')
    assert failure.value.code == 'range_limit'
    with pytest.raises(IngestionError) as failure:
        ProviderTransport._rpc_result(reply, 1, 'eth_getBalance')
    assert failure.value.code == 'rpc_rejected'


@pytest.mark.parametrize('network,span', [('binance-smart-chain', 5000), ('monad', 1000)])
def test_known_infura_window_limits_are_applied_before_the_first_page(network, span):
    import hashlib
    from finsoft.ingestion.domain import encode
    from finsoft.ingestion.evm_token_history import page
    wallets = [{'source_id': 'synthetic', 'address': A, 'from_block': 0}]
    class EmptyLogs:
        def rpc_logs_batch(self, chain, queries):
            assert chain == network
            assert len(queries) == 8
            assert all(int(q['toBlock'], 16) - int(q['fromBlock'], 16) == span - 1 for q in queries)
            return [([], 0) for _ in queries]
    plan = {'ranges': {'token_history': [0, 100000]}, 'token_wallets': wallets,
            'token_scope_sha256': hashlib.sha256(encode(wallets).encode()).hexdigest()}
    result = page({'provider': 'infura', 'config': {'network': network}}, {'plan': plan},
                  {'name': 'token_history', 'cursor': {}}, EmptyLogs())
    assert not result.done and result.cursor == {'block': 4 * span, 'span': span}
