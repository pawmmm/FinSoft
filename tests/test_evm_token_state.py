"""Pinned known-contract state, exact units, failure isolation and replay."""
import json

import httpx
import pytest

from finsoft.ingestion.domain import Fetch, Page, Record
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from finsoft.ingestion.transport import ProviderTransport
from finsoft.ingestion.providers import TRANSFER
from ingestion_fixtures import MemoryCredentials

OWNER, OTHER = '0x'+'11'*20, '0x'+'22'*20
TOKEN, TOKEN2, LATE = '0x'+'aa'*20, '0x'+'bb'*20, '0x'+'00'*19+'01'
BLOCK = '0x'+'44'*32
MAXIMUM = 2**256-1


def log(contract=TOKEN, sender=OTHER, recipient=OWNER, nft=False):
    return {'address': contract, 'topics': [TRANSFER, '0x'+'0'*24+sender[2:], '0x'+'0'*24+recipient[2:]]
        + (['0x'+'0'*63+'1'] if nft else []), 'data': '0x'+format(MAXIMUM,'064x')}


def seed(repository, service, source, logs):
    job = service.create_job(source['id'], JobInput())
    repository.save_page(job['id'], 'token_logs', Page([Record('evm_receipt', 'receipt-'+str(i),
        {'logs': [value]}, 0, block_number=1) for i,value in enumerate(logs)], {}, True),
        [Fetch({'provider': 'synthetic'}, json.dumps(logs).encode(), 200)])
    repository.control(job['id'], 'cancel')


def setup(tmp_path, *, decimals=6, balance=MAXIMUM, contract_code='0x6000', change_anchor=False, deny=False):
    calls = []
    def handle(request):
        data = json.loads(request.content); method = data['method']; calls.append((method,data['params']))
        error = None
        if method == 'eth_chainId': value = '0x1'
        elif method == 'eth_getBlockByNumber':
            changed = change_anchor and any(name == 'eth_call' for name,_ in calls)
            value = {'number': '0xa', 'hash': '0x'+'55'*32 if changed else BLOCK, 'timestamp': '0x65000000'}
        elif method == 'eth_getCode': value = contract_code
        elif method == 'eth_call':
            if deny:
                error = {'code': -32601, 'message': 'method not supported'}; value = None
            elif data['params'][0]['data'] == '0x313ce567':
                if decimals == 'revert':
                    error = {'code': 3, 'message': 'execution reverted'}; value = None
                else: value = decimals if isinstance(decimals,str) else '0x'+format(decimals, '064x')
            else:
                assert data['params'][0]['data'] == '0x70a08231'+'0'*24+OWNER[2:]
                value = balance if isinstance(balance,str) else '0x'+format(balance, '064x')
            assert data['params'][1] == '0xa'
        else: raise AssertionError(method)
        return httpx.Response(200, json={'jsonrpc':'2.0','id':data['id'], **({'error':error} if error else {'result':value})})
    repo = IngestionRepository(tmp_path/'ingestion.sqlite'); credentials = MemoryCredentials()
    service = IngestionService(repo, credentials, httpx.MockTransport(handle))
    source = service.create_source(SourceInput(provider='infura',label='Synthetic wallet',config={'network':'ethereum','address':OWNER}))
    credentials.configure(repo,source)
    return repo,service,source,calls


def finish(service, repo, job):
    for _ in range(20):
        service.step(job['id']); current = repo.job(job['id'])
        if current['status'] not in ('queued','running'): return current
    raise AssertionError('Token fixture did not terminate')


def values(repo, source, family):
    with repo.connection() as db:
        return [json.loads(row[0]) for row in db.execute('SELECT record_json FROM records WHERE source_id=? AND family=?', (source['id'],family))]


@pytest.mark.parametrize('decimals',[0,6,255])
def test_pinned_token_state_preserves_full_uint256_and_does_not_create_history_checkpoint(tmp_path, decimals):
    repo,service,source,calls = setup(tmp_path,decimals=decimals)
    seed(repo,service,source,[log()]);job=service.create_job(source['id'],JobInput(mode='verify_tokens'))
    current=finish(service,repo,job)
    assert current['status']=='completed_with_gaps'
    observed=values(repo,source,'evm_token_balance')[0]
    assert observed['balance_raw']==str(MAXIMUM) and observed['decimals_at_observation']==decimals
    assert observed['block_hash']==BLOCK and observed['scale_scope']=='observed_block_only'
    assert len(values(repo,source,'evm_token_contract'))==len(values(repo,source,'evm_token_metadata'))==1
    assert 'token_state' not in repo.checkpoints(source['id'])
    assert [s['name'] for s in current['streams']]==['token_state']
    assert all(name not in ('eth_getLogs','eth_getTransactionByHash') for name,_ in calls)


@pytest.mark.parametrize('decimals',['revert','0x',256])
def test_missing_or_invalid_optional_scale_keeps_supported_balance_without_defaulting_to_18(tmp_path, decimals):
    repo,service,source,_=setup(tmp_path,decimals=decimals)
    seed(repo,service,source,[log()]);job=service.create_job(source['id'],JobInput(mode='verify_tokens'))
    assert finish(service,repo,job)['status']=='completed_with_gaps'
    assert values(repo,source,'evm_token_balance')[0]['decimals_at_observation'] is None
    assert not values(repo,source,'evm_token_metadata')
    assert any(v['reason']=='token_decimals_unverified_at_observation' for v in values(repo,source,'coverage_gap'))


@pytest.mark.parametrize('balance',['0x','0x01','0x'+'00'*33])
def test_invalid_balance_word_remains_unknown_and_is_not_a_zero_observation(tmp_path,balance):
    repo,service,source,_=setup(tmp_path,balance=balance)
    seed(repo,service,source,[log()]);job=service.create_job(source['id'],JobInput(mode='verify_tokens'))
    assert finish(service,repo,job)['status']=='completed_with_gaps'
    assert not values(repo,source,'evm_token_balance')
    assert any(v['reason']=='token_balance_unverified_at_observation' for v in values(repo,source,'coverage_gap'))


def test_empty_code_has_a_gap_and_no_abi_or_zero_balance_inference(tmp_path):
    repo,service,source,calls=setup(tmp_path,contract_code='0x')
    seed(repo,service,source,[log()]);job=service.create_job(source['id'],JobInput(mode='verify_tokens'))
    assert finish(service,repo,job)['status']=='completed_with_gaps'
    assert not values(repo,source,'evm_token_balance') and not any(name=='eth_call' for name,_ in calls)


def test_global_method_denial_holds_without_fanning_out_to_other_contracts(tmp_path):
    repo,service,source,calls=setup(tmp_path,deny=True)
    seed(repo,service,source,[log(),log(TOKEN2)]);job=service.create_job(source['id'],JobInput(mode='verify_tokens'))
    current=finish(service,repo,job)
    assert current['status']=='blocked' and current['error_code']=='rpc_rejected'
    assert current['streams'][0]['cursor']=={} and not values(repo,source,'evm_token_contract')
    assert sum(name=='eth_call' for name,_ in calls)==1


def test_changed_anchor_keeps_all_observation_records_and_cursor_uncommitted(tmp_path):
    repo,service,source,_=setup(tmp_path,change_anchor=True)
    seed(repo,service,source,[log()]);job=service.create_job(source['id'],JobInput(mode='verify_tokens'))
    current=finish(service,repo,job)
    assert current['status']=='blocked' and current['error_code']=='reorg'
    assert not values(repo,source,'evm_token_balance') and current['streams'][0]['cursor']=={}


def test_candidates_include_cross_source_receipts_but_freeze_late_lower_sorting_contracts(tmp_path):
    repo,service,source,_=setup(tmp_path)
    other=service.create_source(SourceInput(provider='infura',label='Other wallet',config={'network':'ethereum','address':OTHER}))
    seed(repo,service,other,[log(),log(TOKEN2,nft=True),log(LATE,recipient=OTHER)])
    job=service.create_job(source['id'],JobInput(mode='verify_tokens'));service.step(job['id'])
    assert [x['contract'] for x in repo.job(job['id'])['plan']['token_contracts']]==[TOKEN]
    seed(repo,service,other,[log(LATE)])
    assert finish(service,repo,job)['status']=='completed_with_gaps'
    assert [v['contract'] for v in values(repo,source,'evm_token_balance')]==[TOKEN]
    assert [v['contract'] for v in repo.token_contract_candidates(source['id'],10)]==[LATE,TOKEN]


def test_budget_hold_resumes_same_contract_list_without_duplicate_observations(tmp_path):
    repo,service,source,_=setup(tmp_path)
    seed(repo,service,source,[log(),log(TOKEN2)]);job=service.create_job(source['id'],JobInput(mode='verify_tokens',request_limit=10))
    held=finish(service,repo,job)
    assert held['status']=='paused' and held['error_code']=='request_budget'
    assert held['streams'][0]['cursor']['contract_index']==1
    repo.control(job['id'],'resume',10)
    assert finish(service,repo,job)['status']=='completed_with_gaps'
    assert len(values(repo,source,'evm_token_balance'))==2


@pytest.mark.parametrize('parameters',[
    [{'to':TOKEN,'data':'0x095ea7b3'},'0xa'],
    [{'to':TOKEN,'data':'0x313ce567','value':'0x0'},'0xa'],
    [{'to':TOKEN,'data':'0x313ce567'},'latest'],
    [{'to':TOKEN,'data':'0x70a08231'+'ff'*32},'0xa'],
    [{'to':'xpub'+'a'*107,'data':'0x313ce567'},'0xa'],
])
def test_only_bounded_pinned_getter_shapes_can_reach_the_provider(parameters):
    transport=ProviderTransport({'api_key':'a1'*16},10,lambda:'',httpx.MockTransport(lambda _:pytest.fail('Unsafe query reached provider')))
    with pytest.raises(ValueError):transport.rpc('ethereum','eth_call',parameters)
    assert not transport.fetches
