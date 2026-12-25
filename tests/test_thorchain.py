"""Fictional chain-era captures: exact native identity, pagination and state."""
import base64
from copy import deepcopy
import hashlib
import json

from embit import bech32
import pytest

from finsoft.ingestion.configuration import ThorchainConfig
from finsoft.ingestion.domain import Fetch, IngestionError, streams_for
from finsoft.ingestion.public_http import endpoint
from finsoft.ingestion.thorchain import ThorchainAdapter, ERAS, transaction_identity
from finsoft.ingestion.service import IngestionService, SourceInput, JobInput
from finsoft.ingestion.repository import IngestionRepository
from finsoft.protobuf_wire import encode_bytes, encode_text


ADDRESS=bech32.bech32_encode(bech32.Encoding.BECH32,'thor',bech32.convertbits(b'\x01'*20,8,5,True))
RESULT={'code':0,'events':[],'log':'','data':''}
RAW=base64.b64encode(b'fictional public transaction bytes').decode()
TXHASH=hashlib.sha256(base64.b64decode(RAW)).hexdigest().upper()


def block_value(era,height):
    return {'block_id':{'hash':hashlib.sha256((era+str(height)).encode()).hexdigest().upper()},
        'block':{'header':{'chain_id':era,'height':str(height),'time':'2023-01-01T00:00:00.123456789Z'},
                 'data':{'txs':[RAW] if height==5000000 else []}}}


class Public:
    def __init__(self):
        self.fetches=[];self.damage=None

    def public(self,service,path,parameters=None):
        params=parameters or {};era='thorchain-mainnet-v1' if service.endswith('rpc-v1') else 'thorchain-1'
        height=5000100 if era=='thorchain-mainnet-v1' else 17562010
        if path=='/status':
            value={'node_info':{'network':era,'other':{'tx_index':'on'}},'sync_info':{
                'latest_block_height':str(height),'earliest_block_height':str(ERAS[era]['start']),
                'catching_up':era=='thorchain-mainnet-v1'}}
            if self.damage=='live_unsynced' and era=='thorchain-1':value['sync_info']['catching_up']=True
            if self.damage=='wrong_era':value['node_info']['network']='stagenet'
        elif path=='/block':
            value=block_value(era,int(params['height']))
            if self.damage=='block_membership' and int(params['height'])==5000000:value['block']['data']['txs']=[]
            if self.damage=='reorg':value['block_id']['hash']='F'*64
        elif path=='/block_results':
            value={'height':params['height'],'txs_results':[deepcopy(RESULT)]}
            if self.damage=='execution_disagrees':value['txs_results'][0]['log']='different native execution'
            if self.damage=='execution_position':value['txs_results']=[]
        elif path=='/tx_search':
            tx={'hash':TXHASH,'height':'5000000','index':0,'tx':RAW,'tx_result':deepcopy(RESULT)}
            value={'total_count':'1','txs':[tx]} if era=='thorchain-mainnet-v1' else {'total_count':'0','txs':[]}
            if self.damage=='encoded_hash':value={'total_count':'1','txs':[{**tx,'hash':'0'*64}]}
            if self.damage=='wrong_position':value['txs'][0]['index']=1
            if self.damage=='wrong_era_height':value['txs'][0]['height']='1'
            if self.damage=='missing_page':value['txs']=[]
        elif path=='/abci_query':
            amount='100000000000000000000000000000000001'
            coin=encode_text(1,'rune')+encode_text(2,amount)
            payload=encode_bytes(1,coin)
            value={'response':{'code':0,'height':params['height'],'value':base64.b64encode(payload).decode()}}
            if self.damage=='wrong_state_height':value['response']['height']=str(int(params['height'])-1)
        elif path=='/v2/actions':
            value={'count':'1','actions':[{'height':'5000000','date':'1672531200000000000','type':'send',
                'status':'success','in':[],'out':[],'metadata':{'send':{'networkFees':[]}}}]}
        else:raise AssertionError(path)
        envelope=value if path=='/v2/actions' else {'jsonrpc':'2.0','id':-1,'result':value}
        self.fetches.append(Fetch({'provider':service,'method':'GET','path':path,'parameters':params},json.dumps(envelope).encode(),200))
        return envelope,len(self.fetches)-1


def context():
    source={'id':'fictional','provider':'thorchain','config':ThorchainConfig(address=ADDRESS).model_dump(mode='json')}
    adapter=ThorchainAdapter();transport=Public()
    plan=adapter.prepare(source,{'ranges':{s:[0,None] for s in streams_for(source)}},transport)
    return source,adapter,transport,{'plan':plan}


def test_config_accepts_mainnet_bytes_and_selected_eras_without_keys_or_urls():
    c=ThorchainConfig(address=ADDRESS,eras=['thorchain-1','thorchain-mainnet-v1'])
    assert c.eras==['thorchain-mainnet-v1','thorchain-1'] and c.from_height==0
    with pytest.raises(ValueError):ThorchainConfig(address=ADDRESS[:-1]+'q')
    with pytest.raises(ValueError):ThorchainConfig(address=ADDRESS,eras=['thorchain-1','thorchain-1'])
    with pytest.raises(ValueError):ThorchainConfig(address=ADDRESS,url='https://example.com')
    with pytest.raises(ValueError):ThorchainConfig(address=ADDRESS,eras=['stagenet'])


def test_prepare_pins_both_eras_without_interpreting_retired_catching_up_as_missing_history():
    source,adapter,t,job=context();plan=job['plan']
    assert plan['anchor']['epochs']['thorchain-mainnet-v1']['retired_catching_up_flag']
    assert not plan['anchor']['epochs']['thorchain-1']['retired_catching_up_flag']
    assert plan['ranges']['native_current']==[17562001,17562008]
    assert plan['ranges']['native_v1']==[4786560,5000100]
    assert streams_for(source)==['native_v1','native_current','state','protocol','scope']


@pytest.mark.parametrize('damage',['wrong_era','live_unsynced'])
def test_wrong_network_and_unsynced_current_node_cannot_become_an_anchor(damage):
    source,adapter,_,_=context();t=Public();t.damage=damage
    with pytest.raises(IngestionError):adapter.prepare(source,{'ranges':{}},t)


def test_native_pages_preserve_original_bytes_and_independent_executions_for_each_search_scope():
    source,adapter,t,job=context();cursor={};seen=[]
    for i in range(3):
        page=adapter.page(source,job,{'name':'native_v1','cursor':cursor},t)
        assert page.done==(i==2) and not page.checkpoint
        tx=next(r for r in page.records if r.family=='thorchain_transaction')
        assert tx.value['transaction']['tx']==RAW and tx.tx_hash==TXHASH and tx.block_number==5000000
        assert tx.value['timestamp']=='2023-01-01T00:00:00.123456789Z'
        assert any(r.family=='thorchain_execution' for r in page.records)
        q=t.fetches[tx.fetch_index].request['parameters']['query']
        assert 'tx.height' not in q
        seen.append(tx.external_id);cursor=page.cursor
    assert len(set(seen))==1  # Three index observations, one native transaction.


@pytest.mark.parametrize('damage',['encoded_hash','block_membership','execution_disagrees','execution_position',
    'wrong_position','wrong_era_height','missing_page'])
def test_bad_native_proof_cannot_advance_a_cursor(damage):
    source,adapter,t,job=context();t.damage=damage
    with pytest.raises(IngestionError):adapter.page(source,job,{'name':'native_v1','cursor':{}},t)


def test_count_change_and_repeat_are_held_without_skipping_evidence():
    source,adapter,t,job=context()
    with pytest.raises(IngestionError,match='count changed'):
        adapter.page(source,job,{'name':'native_v1','cursor':{'total':2}},t)
    with pytest.raises(IngestionError):
        adapter.page(source,job,{'name':'native_v1','cursor':{'seen':[TXHASH]}},t)


def test_current_empty_index_is_scoped_without_proving_older_history():
    source,adapter,t,job=context()
    p=adapter.page(source,job,{'name':'native_current','cursor':{}},t)
    assert p.coverage_status=='thorchain_address_index_only' and not p.checkpoint
    assert p.records[0].family=='thorchain_search_scope'
    assert p.records[0].value['total_indexed_rows']==0 and p.records[0].value['search_is_address_index_only']
    scope=adapter.page(source,job,{'name':'scope','cursor':{}},t).records[0].value
    assert scope['legacy_era']['status']=='archive_endpoint_not_configured'


def test_pinned_bank_state_keeps_huge_atomic_units_exact():
    source,adapter,t,job=context();p=adapter.page(source,job,{'name':'state','cursor':{}},t)
    v=p.records[0].value
    assert v['rows']==[{'denom':'rune','amount':'100000000000000000000000000000000001'}]
    assert v['block_number']==17562008 and p.done and not p.checkpoint
    request=t.fetches[p.records[0].fetch_index].request['parameters']
    assert request['height']=='17562008' and request['prove']=='false'


def test_unpinned_state_cannot_turn_into_a_valid_balance():
    source,adapter,t,job=context();t.damage='wrong_state_height'
    with pytest.raises(IngestionError):adapter.page(source,job,{'name':'state','cursor':{}},t)


def test_protocol_summaries_remain_separate_unadopted_evidence():
    source,adapter,t,job=context();p=adapter.page(source,job,{'name':'protocol','cursor':{}},t)
    assert p.done and not p.checkpoint and p.coverage_status=='thorchain_protocol_index_only'
    assert p.records[0].family=='thorchain_protocol_action'
    assert 'not native chain quantities' in p.records[0].value['scope']


def test_changed_anchor_is_a_reorg_hold():
    source,adapter,t,job=context();t.damage='reorg'
    with pytest.raises(IngestionError) as e:adapter.check_anchor(source,job['plan'],t)
    assert e.value.code=='reorg'


@pytest.mark.parametrize('service,path',[('thorchain:rpc-v1','/broadcast_tx_commit'),('thorchain:rpc-current','/unsafe_flush_mempool'),
    ('thorchain:api','/cosmos/tx/v1beta1/txs'),('thorchain:midgard','/v2/../actions'),('thorchain:arbitrary','/status')])
def test_transport_exposes_no_write_or_arbitrary_routes(service,path):
    with pytest.raises(ValueError):endpoint(service,path,None)


def test_source_and_jobs_are_public_and_do_not_require_or_read_a_key(tmp_path):
    repo=IngestionRepository(tmp_path/'app.sqlite');service=IngestionService(repo)
    source=service.create_source(SourceInput(provider='thorchain',label='Fictional THOR wallet',config={'address':ADDRESS}))
    assert source['credentials_ready'] and source['owner_id'] is None
    job=service.create_job(source['id'],JobInput())
    assert set(job['plan']['ranges'])==set(streams_for(source))
    assert all(r==[0,None] for r in job['plan']['ranges'].values())
