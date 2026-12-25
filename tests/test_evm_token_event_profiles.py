"""Versioned discovery scopes must not reuse narrower historical coverage."""
from copy import deepcopy

import pytest

from finsoft.ingestion import evm_token_history as tokens
from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.providers import InfuraAdapter
from test_evm_token_history import A, B, OTHER, TX1, TX2, TX3, group, log, run, setup, topic
from chain_test_helpers import erc1155_data


def candidate(tx=TX1, *, batch=False, pairs=((7, 3),), sender=OTHER, recipient=B, operator=OTHER, height=10):
    data = erc1155_data(pairs, batch)
    return log(tx, height, [tokens.BATCH if batch else tokens.SINGLE,
        topic(operator), topic(sender), topic(recipient)], '0x' + data.hex())


def test_new_jobs_find_erc1155_only_receipts_and_sends_verify_native_execution_and_keep_unknown_money(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    archive.height = 199
    operator_only = '0x' + '88' * 32
    self_tx = '0x' + '99' * 32
    archive.logs = [candidate(batch=True, pairs=((2**256-1, 2**256-1), (7, 5), (7, 0))),
        candidate(TX2, sender=A, recipient=OTHER, pairs=((8, 2),), height=11),
        candidate(TX3, sender=A, recipient=B, pairs=((9, 4),), height=12),
        candidate(operator_only, operator=A, recipient=OTHER, height=13),
        candidate(self_tx, sender=B, recipient=B, pairs=((10, 9),), height=14)]
    job = group(service, first, second)
    assert job['plan']['token_event_profile'] == tokens.PROFILE
    assert run(service, repo, job)['status'] == 'completed_with_gaps'
    current = repo.job(job['id'])
    assert current['plan']['anchor']['token_event_profile'] == tokens.PROFILE
    assert set(archive.proved) == {TX1, TX2, TX3, self_tx}
    assert len(repo.latest_values(first['id'], 'evm_log')) == 4
    saved_range = repo.latest_values(first['id'], 'evm_token_history_range')[0]
    assert saved_range['token_event_profile'] == tokens.PROFILE and 'ERC-1155' in saved_range['scope']
    assert repo.checkpoints(first['id'])['token_history']['range_end'] == '199'
    controls = []
    assert all(c['status'] == 'coalesced_native_log_evidence' for c in controls)


def legacy_job(repo, first, second):
    plan = tokens.wallet_plan(repo, first, [first['id'], second['id']])
    plan.pop('token_event_profile')
    plan['token_history_scope'] = tokens.SCOPE
    plan.update(prepared=False, ranges={'token_history': [0, None], 'rpc_transactions': [0, None]}, previous_anchors=[])
    return repo.create_job(first['id'], 'discover_tokens', plan, ['token_history', 'rpc_transactions'], 1000)


def test_legacy_jobs_and_range_identities_stay_exact_but_their_checkpoint_cannot_skip_new_event_history(tmp_path):
    repo, service, first, second, archive = setup(tmp_path)
    archive.height = 199
    archive.logs = [candidate()]
    old = legacy_job(repo, first, second)
    assert run(service, repo, old)['status'] == 'completed_with_gaps'
    assert not repo.latest_values(first['id'], 'evm_log') and not archive.proved
    saved = repo.job(old['id'])
    assert 'token_event_profile' not in saved['plan']['anchor']
    assert repo.latest_values(first['id'], 'evm_token_history_range')[0]['scope'] == tokens.SCOPE
    with repo.connection() as db:
        row = db.execute("SELECT external_id FROM records WHERE family='evm_token_history_range'").fetchone()
    anchor = saved['plan']['anchor']
    assert row[0] == f"1:{saved['plan']['token_scope_sha256']}:0:199:{anchor['block_hash']}"
    new = group(service, first, second)
    assert new['plan']['ranges']['token_history'] == [0, None]
    assert new['plan']['previous_anchors'] == []
    assert run(service, repo, new)['status'] == 'completed_with_gaps'
    assert archive.proved == [TX1]
    assert repo.job(old['id']) == saved
    repeat = group(service, first, second)
    assert repeat['plan']['ranges']['token_history'] == [135, None]
    assert len(repeat['plan']['previous_anchors']) == 1


@pytest.mark.parametrize('network,legacy,windows,queries', [
    ('ethereum', False, 3, 15), ('base', False, 4, 16),
    ('ethereum', True, 4, 12), ('base', True, 4, 8)])
def test_event_profile_fits_transport_batch_bound_and_preserves_legacy_window_geometry(tmp_path, network, legacy, windows, queries):
    repo, _, first, second, _ = setup(tmp_path)
    plan = tokens.wallet_plan(repo, first, [first['id'], second['id']])
    if legacy:
        plan.pop('token_event_profile'); plan['token_history_scope'] = tokens.SCOPE
    plan['ranges'] = {'token_history': [0, 100000]}
    class Empty:
        def rpc_logs_batch(self, actual, batch):
            assert actual == network and len(batch) == queries <= 16
            assert all(int(q['toBlock'], 16) - int(q['fromBlock'], 16) == 9999 for q in batch)
            return [([], 0) for _ in batch]
    page = tokens.page({'provider': 'infura', 'config': {'network': network}}, {'plan': plan},
                       {'name': 'token_history', 'cursor': {}}, Empty())
    assert page.cursor == {'block': windows * 10000, 'span': 10000} and not page.done


@pytest.mark.parametrize('damage', ['unknown', 'null', 'missing_anchor_profile', 'changed_anchor_profile', 'legacy_with_profile_anchor'])
def test_unknown_or_conflicting_profiles_fail_before_any_provider_read(tmp_path, damage):
    repo, _, first, second, _ = setup(tmp_path)
    plan = tokens.wallet_plan(repo, first, [first['id'], second['id']])
    plan.update(prepared=True, ranges={'token_history': [0, 199]},
        anchor={'chain_id': 1, 'block_number': 199, 'block_hash': '0x' + 'ee' * 32, 'token_event_profile': tokens.PROFILE})
    if damage == 'unknown': plan['token_event_profile'] = 'unknown_v999'
    elif damage == 'null': plan['token_event_profile'] = None
    elif damage == 'missing_anchor_profile': plan['anchor'].pop('token_event_profile')
    elif damage == 'changed_anchor_profile': plan['anchor']['token_event_profile'] = 'unknown_v999'
    else:
        plan.pop('token_event_profile'); plan['token_history_scope'] = tokens.SCOPE
    class NoIO:
        def __getattr__(self, name):
            pytest.fail('Invalid event profile reached provider transport: ' + name)
    for call in (lambda: tokens.page(first, {'plan': plan}, {'name': 'token_history', 'cursor': {}}, NoIO()),
                 lambda: InfuraAdapter(repo).prepare(first, plan, NoIO()),
                 lambda: InfuraAdapter(repo).page(first, {'plan': plan}, {'name': 'token_history', 'cursor': {}}, NoIO())):
        with pytest.raises(IngestionError, match='event profile'): call()


@pytest.mark.parametrize('damage', ['single_short', 'padding', 'batch_offsets', 'batch_counts', 'batch_tail', 'batch_too_many'])
def test_malformed_or_oversized_erc1155_events_retain_original_response_but_cannot_checkpoint(tmp_path, damage):
    repo, service, first, second, archive = setup(tmp_path)
    archive.height = 199
    row = candidate(batch=damage.startswith('batch'))
    if damage == 'single_short': row['data'] = row['data'][:-2]
    elif damage == 'padding': row['topics'][1] = '0x' + 'ff' * 12 + OTHER[2:]
    elif damage == 'batch_offsets': row['data'] = '0x' + format(96, '064x') + row['data'][66:]
    elif damage == 'batch_counts': row['data'] = row['data'][:258] + format(2, '064x') + row['data'][322:]
    elif damage == 'batch_tail': row['data'] += '00' * 32
    elif damage == 'batch_too_many':
        words = [64, 96 + 32 * 65, 65, *range(65), 65, *([1] * 65)]
        row['data'] = '0x' + ''.join(format(v, '064x') for v in words)
    archive.logs = [row]
    current = run(service, repo, group(service, first, second))
    assert current['status'] == 'blocked' and current['error_code'] == 'log_filter'
    assert current['streams'][0]['cursor'] == {} and not repo.checkpoints(first['id'])
    assert not repo.latest_values(first['id'], 'evm_log')
    with repo.connection() as db:
        assert db.execute('SELECT COUNT(*) FROM payloads').fetchone()[0] >= 3


@pytest.mark.parametrize('batch,pairs', [(False, ((2**256-1, 2**256-1),)),
    (True, ()), (True, ((7, 0), (7, 2))), (True, tuple((i, 1) for i in range(64)))])
def test_canonical_candidate_ABI_has_the_erc1155_event_shape(batch, pairs):
    row = candidate(batch=batch, pairs=pairs)
    original = deepcopy(row)
    assert tokens.erc1155_shape(row['topics'], row['data'])
    assert row == original


@pytest.mark.parametrize('damage', [None, 'unknown', 'anchor'])
def test_blocked_window_refinement_cannot_change_or_silently_accept_an_event_profile(tmp_path, damage):
    from finsoft.ingestion.evm_token_retry import narrowed_cursor
    from test_evm_token_retry import setup as blocked_fixture
    repo, source, job = blocked_fixture(tmp_path)
    job['plan']['token_event_profile'] = tokens.PROFILE
    job['plan']['anchor']['token_event_profile'] = tokens.PROFILE
    original = deepcopy(job)
    if damage == 'unknown': job['plan']['token_event_profile'] = 'unknown'
    elif damage == 'anchor': job['plan']['anchor'].pop('token_event_profile')
    if damage:
        with pytest.raises(IngestionError, match='event profile'):
            narrowed_cursor(source, job, job['streams'][0], 100, 5000, 2500)
    else:
        assert narrowed_cursor(source, job, job['streams'][0], 100, 5000, 2500) == {'block': 100, 'span': 2500}
        assert job == original
    assert 'token_event_profile' not in repo.job(job['id'])['plan']
