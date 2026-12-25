"""Authenticated address discovery remains separate from native execution proof."""
import json

import httpx
import pytest

from finsoft.ingestion.credentials import validate_secret
from finsoft.ingestion.domain import IngestionError, streams_for
from finsoft.ingestion.evm_index import indexed_page
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import CredentialInput, IngestionService, JobInput, SourceInput
from finsoft.ingestion.transport import ProviderTransport
from ingestion_fixtures import ADDRESS, TX, MemoryCredentials, SyntheticProvider

PRO_KEY = 'proapi_synthetic_read_only_index_key'
INFURA_KEY = 'a1' * 16


def drain(service, job):
    for _ in range(50):
        result = service.repository.job(job['id'])
        if result['status'] not in ('queued', 'running'):
            return result
        service.step(job['id'])
    pytest.fail('Bounded synthetic job did not finish')


def prepare(tmp_path, status=200, internal=False):
    repo = IngestionRepository(tmp_path/'ingestion.sqlite')
    creds, native, calls = MemoryCredentials(), SyntheticProvider(), []

    def handler(request):
        calls.append(request)
        if request.url.host == 'api.blockscout.com':
            assert request.method == 'GET'
            assert request.url.path.startswith('/1/api/v2/addresses/' + ADDRESS + '/')
            assert request.headers['Authorization'] == 'Bearer ' + PRO_KEY
            assert PRO_KEY not in str(request.url) and INFURA_KEY not in str(request.headers)
            if status != 200:
                return httpx.Response(status, json={'message':'Access denied'})
            first = (request.url.path.endswith('/transactions') or internal and request.url.path.endswith('/internal-transactions')) and 'block_number' not in request.url.params
            return httpx.Response(200, json={
                'items':[{'hash':TX,'block_number':11,'value':'untrusted-index-value'}] if first else [],
                'next_page_params':{'block_number':11,'index':0} if first else None})
        assert PRO_KEY not in str(request.url) + str(request.headers)
        if internal:
            wire=json.loads(request.content);method=wire['method']
            sender='0x'+'22'*20;contract='0x'+'44'*20
            if method=='debug_traceTransaction':
                return httpx.Response(200,json={'jsonrpc':'2.0','id':wire['id'],'result':{
                    'type':'CALL','from':sender,'to':contract,'value':'0x0',
                    'calls':[{'type':'CALL','from':contract,'to':ADDRESS,'value':'0x7b'}]}})
            if method in ('eth_getTransactionByHash','eth_getTransactionReceipt'):
                value=native.handle(request).json();value['result'].update({'from':sender,'to':contract})
                if method=='eth_getTransactionByHash':value['result'].update(value='0x0',input='0x12345678')
                else:value['result']['logs']=[]
                return httpx.Response(200,json=value)
        return native.handle(request)

    service = IngestionService(repo, creds, httpx.MockTransport(handler))
    source = service.create_source(SourceInput(label='Synthetic indexed wallet', provider='infura',
        config={'network':'ethereum','address':ADDRESS,'from_block':10,'indexed_history':True}))
    creds.configure(repo, source)
    index = service.create_credential(CredentialInput(label='Synthetic Blockscout',provider='blockscout_pro'))
    creds.values[index['id']] = {'api_key':PRO_KEY}
    repo.configured(index['id'])
    return repo, service, creds, source, index, calls


def test_complete_index_job_uses_auxiliary_key_native_proof_and_idempotent_incremental(tmp_path):
    repo, service, creds, source, index, calls = prepare(tmp_path)
    before_secret = dict(creds.values[source['credential_id']])
    first = service.create_job(source['id'],JobInput(request_limit=100))
    assert first['plan']['blockscout_pro_credential_id'] == index['id']
    assert [x['name'] for x in first['streams']] == [
        'indexed_transactions','indexed_internal','indexed_tokens','rpc_transactions','rpc_calls','state']
    final = drain(service, first)
    assert final['status'] in ('completed','completed_with_gaps'), final
    assert creds.values[source['credential_id']] == before_secret
    with repo.connection() as db:
        assert db.execute("SELECT count(*) FROM records WHERE family='evm_transaction_block'").fetchone()[0] == 1
        value = json.loads(db.execute("SELECT record_json FROM records WHERE family='evm_transaction'").fetchone()[0])
        assert value['value'] == '0x0'  # The index's amount was never adopted.
        count = db.execute('SELECT count(*) FROM records').fetchone()[0]
        metadata = '\n'.join(r[0] for r in db.execute('SELECT request_json FROM fetches'))
        assert 'blockscout_pro' in metadata and PRO_KEY not in metadata and INFURA_KEY not in metadata
    second = drain(service,service.create_job(source['id'],JobInput(mode='incremental',request_limit=100)))
    assert second['status'] in ('completed','completed_with_gaps'), second
    with repo.connection() as db:
        assert db.execute('SELECT count(*) FROM records').fetchone()[0] == count
    assert not any(b'eth_getLogs' in x.content for x in calls)
    assert PRO_KEY.encode() not in repo.path.read_bytes()


def test_access_denial_holds_cursor_and_does_not_silently_fall_back(tmp_path):
    repo, service, _, source, _, calls = prepare(tmp_path,403)
    final = drain(service,service.create_job(source['id'],JobInput(request_limit=100)))
    assert final['status'] == 'blocked' and final['error_code'] == 'blockscout_access'
    assert final['streams'][0]['cursor'] == {}
    assert all(x.url.host != 'api.routescan.io' for x in calls)
    assert repo.records(source['id'])['total'] == 0


def test_job_reference_is_fixed_and_ambiguous_configured_keys_are_rejected(tmp_path):
    repo, service, _, source, index, _ = prepare(tmp_path)
    repo.configured(index['id'])
    old = service.create_job(source['id'],JobInput())
    repo.control(old['id'],'cancel')
    second = service.create_credential(CredentialInput(label='Second index',provider='blockscout_pro'))
    repo.configured(second['id'])
    with pytest.raises(ValueError,match='Only one configured'):
        service.create_job(source['id'],JobInput())
    assert repo.job(old['id'])['plan']['blockscout_pro_credential_id'] == index['id']


def test_legacy_registered_configuration_defaults_to_no_native_block_scan():
    source = {'provider':'infura','config':{'network':'ethereum','address':ADDRESS,'indexed_history':True}}
    assert streams_for(source) == ['indexed_transactions','indexed_internal','indexed_tokens','rpc_transactions','rpc_calls','state']


def test_first_automatic_incremental_trace_uses_index_window_not_old_contract_backlog(tmp_path):
    repo,service,_,source,_,_=prepare(tmp_path)
    anchor={'chain_id':1,'block_number':500,'block_hash':'0x'+f'{500:064x}'}
    with repo.connection(True) as db:
        for name in ('indexed_transactions','indexed_internal','indexed_tokens'):
            db.execute('INSERT INTO checkpoints VALUES(?,?,?,?)',(source['id'],name,'500',json.dumps(anchor)))
    job=service.create_job(source['id'],JobInput(mode='incremental'))
    assert job['plan']['ranges']['rpc_calls'][0]==436
    assert job['plan']['ranges']['rpc_transactions'][0]==10
    repo.control(job['id'],'cancel')
    explicit=service.create_job(source['id'],JobInput(mode='verify_calls'))
    assert explicit['plan']['ranges']['rpc_calls'][0]==10


@pytest.mark.parametrize('stale_hash_cursor',[False,True])
def test_new_ethereum_history_job_automatically_verifies_internal_value_and_reuses_trace(tmp_path,stale_hash_cursor):
    repo,service,_,source,_,calls=prepare(tmp_path,internal=True)
    job=service.create_job(source['id'],JobInput(request_limit=100))
    if stale_hash_cursor:
        for _ in range(30):
            streams={r['name']:r for r in repo.job(job['id'])['streams']}
            if streams['rpc_transactions']['status']=='completed' and streams['rpc_calls']['status']!='completed':break
            service.step(job['id'])
        else:pytest.fail('The synthetic RPC proof stage did not finish')
        with repo.connection(True) as db:
            db.execute("UPDATE job_streams SET cursor_json=? WHERE job_id=? AND name='rpc_calls'",
                (json.dumps({'after':'0x'+'ff'*32}),job['id']))
    final=drain(service,job)
    assert final['status'] in ('completed','completed_with_gaps'),final
    with repo.connection() as db:
        trace=json.loads(db.execute("SELECT record_json FROM records WHERE family='evm_call_trace'").fetchone()[0])
        assert trace['calls'][0]['value']=='0x7b'
    assert sum(json.loads(r.content).get('method')=='debug_traceTransaction' for r in calls if r.method=='POST')==1
    again=drain(service,service.create_job(source['id'],JobInput(mode='incremental',request_limit=100)))
    assert again['status'] in ('completed','completed_with_gaps'),again
    assert sum(json.loads(r.content).get('method')=='debug_traceTransaction' for r in calls if r.method=='POST')==1


@pytest.mark.parametrize('key',['https://api.blockscout.com/proapi_secret','not-a-Pro-key','00000000-0000-0000-0000-000000000000','proapi_short','proapi_bad\nvalue'])
def test_invalid_key_is_rejected_without_echo(key):
    with pytest.raises(IngestionError) as err:
        validate_secret('blockscout_pro',{'api_key':key})
    assert key not in err.value.message


def test_authenticated_response_echo_is_not_retained():
    t = ProviderTransport({'api_key':INFURA_KEY,'blockscout_api_key':PRO_KEY},10,lambda:'unused',
        httpx.MockTransport(lambda request: httpx.Response(403,json={'message':PRO_KEY})))
    with pytest.raises(IngestionError,match='credential material'):
        t.public('blockscout:base','/api/v2/addresses/'+ADDRESS+'/transactions')
    assert t.fetches[-1].body == b''
    assert PRO_KEY not in json.dumps(t.fetches[-1].request)


def test_pagination_cannot_supply_credential_parameters():
    t = ProviderTransport({'blockscout_api_key':PRO_KEY},10,lambda:'unused',
        httpx.MockTransport(lambda request: pytest.fail('No request permitted')))
    with pytest.raises(ValueError,match='Credential fields'):
        t.public('blockscout:base','/api/v2/addresses/'+ADDRESS+'/transactions',{'apikey':'attacker-value'})
    assert t.fetches == []
