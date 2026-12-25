"""An unused receive address must not hide its encoded stake account history."""
import json
import httpx
import pytest

from finsoft.cardano_address import encode, stake_address
from finsoft.ingestion.cardano import CardanoAdapter
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, SourceInput
from finsoft.ingestion.transport import ProviderTransport
from finsoft.ingestion.domain import IngestionError

RECEIVE = encode('addr', bytes([1]) + bytes([1])*28 + bytes([3])*28)
USED = encode('addr', bytes([1]) + bytes([2])*28 + bytes([3])*28)
STAKE = stake_address(RECEIVE)


def setup(tmp_path, handle):
    repository = IngestionRepository(tmp_path/'ingestion.sqlite')
    service = IngestionService(repository)
    source = service.create_source(SourceInput(provider='cardano', label='Unused receive', config={'address': RECEIVE}))
    transport = ProviderTransport({}, 10, lambda:'', httpx.MockTransport(handle))
    return repository, source, transport, CardanoAdapter(repository)


def test_empty_payment_index_still_discovers_the_locally_encoded_stake_and_used_addresses(tmp_path):
    requests = []
    def handle(request):
        requests.append(request); body = json.loads(request.content)
        if request.url.path.endswith('/address_info'):
            assert body == {'_addresses': [RECEIVE]}; value = []
        else:
            assert request.url.path.endswith('/account_addresses') and body['_stake_addresses'] == [STAKE]
            value = [{'stake_address': STAKE, 'addresses': [USED]}]
        return httpx.Response(200,json=value)
    repo, source, transport, adapter = setup(tmp_path, handle)
    first = adapter.page(source, {}, {'name': 'discovery', 'cursor': {}}, transport)
    references = [record for record in first.records if record.family=='cardano_stake_reference']
    assert len(references)==1 and references[0].value['source']=='locally_decoded_cip19_base_address'
    # Discovery reads the credential directly too, so a saved older job or an
    # empty provider index cannot omit it before a new reference is committed.
    assert adapter.stakes(source)==[STAKE]
    second = adapter.page(source, {}, {'name': 'discovery', 'cursor': first.cursor}, transport)
    assert second.done and second.records[0].value['address']==USED
    assert len(requests)==2


def test_provider_cannot_replace_the_stake_credential_in_the_supplied_base_address(tmp_path):
    other = encode('stake', bytes([0xe1])+bytes([9])*28)
    repo, source, transport, adapter = setup(tmp_path, lambda r:httpx.Response(200,json=[{'address':RECEIVE,'stake_address':other}]))
    with pytest.raises(IngestionError) as error:
        adapter.page(source, {}, {'name':'discovery','cursor':{}}, transport)
    assert error.value.code=='wrong_network'


@pytest.mark.parametrize('candidate',[encode('addr',bytes([0])+bytes(56)),USED[:-1]+'q',encode('addr',bytes([1])+bytes([2])*28+bytes([8])*28)])
def test_associated_payment_rows_need_a_valid_mainnet_address_with_the_same_stake(tmp_path,candidate):
    repo, source, transport, adapter = setup(tmp_path, lambda r:httpx.Response(200,json=[{'stake_address':STAKE,'addresses':[candidate]}]))
    with pytest.raises(IngestionError) as error:
        adapter.page(source, {}, {'name':'discovery','cursor':{'phase':'associated','stake_index':0}}, transport)
    assert error.value.code=='wrong_network'
