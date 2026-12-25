"""Blockchair authentication, local secret import and full-worker evidence guards."""
import json
import os
import sys

import httpx
import pytest

from finsoft.ingestion import __main__ as cli
from finsoft.ingestion.credential_files import read_blockchair_key_file
from finsoft.ingestion.credentials import validate_secret
from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import CredentialInput, IngestionService, JobInput, SourceInput
from finsoft.ingestion.transport import ProviderTransport
from ingestion_fixtures import MemoryCredentials

KEY = 'synthetic-blockchair-read-key'
ADDRESS = 'L' + 'a'*33
TX = 'b'*64
EXACT = '0.123456789012345678901234567890'


@pytest.mark.parametrize('contents', [KEY, '\ufeff'+KEY+'\r\n', json.dumps({'key': KEY}), json.dumps({'api_key': KEY}), json.dumps(KEY)])
def test_key_files_preserve_input_and_do_not_echo(tmp_path, contents):
    path = tmp_path/'local-key.txt'
    path.write_text(contents)
    original = path.read_bytes()
    assert read_blockchair_key_file(path) == {'api_key': KEY}
    assert path.read_bytes() == original


@pytest.mark.parametrize('contents', ['', KEY+'\nsecond-line', 'x'*4097, '{"api_key":"'+KEY+'","api_key":"other"}', json.dumps({'api_key':KEY,'key':KEY}), json.dumps({'api_key':[KEY]})])
def test_bad_key_files_fail_safely(tmp_path, contents):
    path = tmp_path/'local-key.txt';path.write_text(contents)
    with pytest.raises(IngestionError) as result:
        read_blockchair_key_file(path)
    assert KEY not in result.value.message
    if contents:
        assert contents not in result.value.message


def test_nonregular_key_file_is_rejected_without_waiting(tmp_path):
    path=tmp_path/'pipe';os.mkfifo(path)
    with pytest.raises(IngestionError):read_blockchair_key_file(path)


def test_cli_file_import_uses_keychain_without_terminal_or_stdin_secret(tmp_path, monkeypatch, capsys):
    repository=IngestionRepository(tmp_path/'private.sqlite')
    item=IngestionService(repository).create_credential(CredentialInput(provider='blockchair',label='Blockchair'))
    path=tmp_path/'key.txt';path.write_text(KEY+'\n');before=path.read_bytes()
    monkeypatch.setattr(sys.stdin,'isatty',lambda:False)
    saved=[]
    monkeypatch.setattr(cli.Credentials,'set',lambda self,reference,value:saved.append((reference,value)))
    monkeypatch.setattr(cli,'read_hidden',lambda *args:pytest.fail('Should read only the specified file'))
    monkeypatch.setattr(sys,'argv',['ingestion','--database',str(repository.path),'credentials',item['id'],'--key-file',str(path)])
    cli.main()
    assert saved==[(item['id'],{'api_key':KEY})]
    assert repository.credential(item['id'])['configured']==1 and not repository.sources()
    assert KEY.encode() not in repository.path.read_bytes() and path.read_bytes()==before
    output=capsys.readouterr();assert KEY not in output.out+output.err


def test_file_import_rejects_wrong_credential_provider_before_reading(tmp_path, monkeypatch):
    repository=IngestionRepository(tmp_path/'private.sqlite')
    item=repository.add_credential('Wrong provider','binance_us')
    monkeypatch.setattr(sys.stdin,'isatty',lambda:False)
    monkeypatch.setattr(cli,'read_blockchair_key_file',lambda *args:pytest.fail('Wrong provider file was read'))
    monkeypatch.setattr(sys,'argv',['ingestion','--database',str(repository.path),'credentials',item['id'],'--key-file',str(tmp_path/'unused')])
    with pytest.raises(SystemExit):cli.main()
    assert repository.credential(item['id'])['configured']==0


def test_authenticated_public_transport_does_not_forward_keys_to_other_services():
    requests=[]
    def handle(request):
        requests.append(request)
        assert ('key' in request.url.params)==(request.url.host=='api.blockchair.com')
        return httpx.Response(200,json={'data':{}})
    t=ProviderTransport({'api_key':KEY},10,lambda:1,httpx.MockTransport(handle))
    t.public('blockchair','/litecoin/stats')
    t.public('koios','/tip')
    assert requests[0].url.params['key']==KEY
    assert all(KEY not in json.dumps(f.request) and 'key' not in f.request['parameters'] for f in t.fetches)
    with pytest.raises(ValueError):t.public('blockchair','/litecoin/stats',{'key':KEY})
    assert len(requests)==2


def test_blockchair_key_echo_is_discarded_before_storage():
    t=ProviderTransport({'api_key':KEY},5,lambda:1,httpx.MockTransport(lambda r:httpx.Response(403,json={'error':KEY})))
    with pytest.raises(IngestionError) as result:t.public('blockchair','/litecoin/stats')
    assert result.value.code=='credential_echo' and t.fetches[0].body==b''
    assert KEY not in json.dumps(t.fetches[0].request)


def test_url_encoded_key_echo_is_also_discarded():
    from urllib.parse import quote
    secret = 'synthetic/read+key&with=punctuation'
    assert validate_secret('blockchair', {'api_key': secret})['api_key'] == secret
    t=ProviderTransport({'api_key':secret},5,lambda:1,httpx.MockTransport(
        lambda r:httpx.Response(403,json={'request_url':str(r.url)})))
    with pytest.raises(IngestionError) as result:t.public('blockchair','/litecoin/stats')
    assert result.value.code=='credential_echo' and t.fetches[0].body==b''
    assert quote(secret,safe='') not in json.dumps(t.fetches[0].request)


def test_blockchair_worker_authenticates_paging_and_preserves_exact_transactions(tmp_path):
    def handle(request):
        assert request.url.host=='api.blockchair.com' and request.method=='GET'
        assert request.url.params['key']==KEY
        if request.url.path.endswith('/stats'):value={'data':{'blocks':1000},'context':{'state':999}}
        elif '/dashboards/transaction/' in request.url.path:
            value={'data':{TX:{'transaction':{'block_id':900,'fee':123},'inputs':[],'outputs':[{'value':EXACT}]}}}
        else:value={'data':{ADDRESS:{'address':{'balance':EXACT},'transactions':[] if request.url.params.get('offset')=='1' else [TX]}}}
        return httpx.Response(200,json=value)
    repository=IngestionRepository(tmp_path/'private.sqlite');credentials=MemoryCredentials()
    service=IngestionService(repository,credentials,httpx.MockTransport(handle))
    source=service.create_source(SourceInput(provider='blockchair',label='Authenticated Litecoin',config={'network':'litecoin','address':ADDRESS}))
    job=service.create_job(source['id'],JobInput(request_limit=100))
    service.step(job['id']);assert repository.job(job['id'])['error_code']=='credentials_missing'
    credentials.values[source['credential_id']]={'api_key':KEY};repository.configured(source['credential_id'])
    from finsoft.ingestion.service import ControlInput
    service.control(job['id'],ControlInput(action='resume'))
    for _ in range(20):
        service.step(job['id'])
        if repository.job(job['id'])['status'] not in ('queued','running'):break
    assert repository.job(job['id'])['status']=='completed_with_gaps'
    values=repository.latest_values(source['id'],'utxo_transaction')
    assert len(values)==1 and values[0]['outputs'][0]['value']==EXACT
    with repository.connection() as db:
        assert all(KEY not in r[0] for r in db.execute('SELECT request_json FROM fetches'))
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
    assert KEY.encode() not in repository.path.read_bytes()
    with pytest.raises(ValueError):service.create_source(SourceInput(provider='blockchair',label='Wrong network',config={'network':'bitcoin','address':ADDRESS}))
