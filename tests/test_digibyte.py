"""Synthetic mainnet identity, address scope and exact DigiByte base units."""
import json

from embit import bech32
import httpx
import pytest

from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from finsoft.ingestion.utxo import CHAIN_GENESIS as GENESIS

DGB_GENESIS = GENESIS['digibyte']

OWN = bech32.encode('dgb', 0, bytes([1])*20)
OTHER = bech32.encode('dgb', 0, bytes([2])*20)


@pytest.mark.parametrize('flag,expected', [(None, 'completed_with_gaps'), ('network', 'blocked'), ('scope', 'blocked')])
def test_digibyte_single_address_history_verifies_genesis_and_preserves_integer_units(tmp_path, flag, expected):
    calls = []
    def handle(request):
        calls.append(request); path = request.url.path
        assert request.url.host == 'digiexplorer.info' and request.method == 'GET' and not request.content
        if path == '/api/blocks/tip/height':
            return httpx.Response(200, text='100')
        if path.startswith('/api/block-height/'):
            return httpx.Response(200, text=('0'*64 if flag == 'network' else DGB_GENESIS) if path.endswith('/0') else 'f'*64)
        if path == '/api/address/'+OWN:
            return httpx.Response(200, json={'address': OWN, 'chain_stats': {'tx_count': 1}})
        if path.endswith('/chain'):
            return httpx.Response(200, json=[{'txid': 'a'*64, 'fee': 321, 'vin': [],
                'vout': [{'scriptpubkey_address': OTHER if flag == 'scope' else OWN, 'value': 1234567890123456789}],
                'status': {'confirmed': True, 'block_height': 80, 'block_time': 1700000000}}])
        if path.endswith('/chain/'+'a'*64):
            return httpx.Response(200, json=[])
        raise AssertionError('Unexpected public route')
    repository = IngestionRepository(tmp_path/'input.sqlite'); service = IngestionService(repository, http_transport=httpx.MockTransport(handle))
    source = service.create_source(SourceInput(provider='utxo', label='Synthetic DigiByte', config={'network': 'digibyte', 'address': OWN}))
    job = service.create_job(source['id'], JobInput())
    for _ in range(8):
        service.step(job['id']); result = repository.job(job['id'])
        if result['status'] not in ('queued','running'):
            break
    assert result['status'] == expected
    if flag:
        assert result['error_code'] == ('wrong_network' if flag == 'network' else 'address_scope')
    else:
        assert result['plan']['anchor']['network'] == 'digibyte'
        row = repository.latest_values(source['id'], 'utxo_transaction')[0]
        assert row['vout'][0]['value'] == 1234567890123456789
        assert not repository.checkpoints(source['id'])


def test_digibyte_rejects_wrong_checksum_or_an_extended_key_before_provider_calls(tmp_path):
    service = IngestionService(IngestionRepository(tmp_path/'input.sqlite'))
    for config in ({'address': OWN[:-1]+'q'}, {'address': bech32.encode('dgbt',0,bytes([1])*20)}, {'xpub': 'xpub'+'1'*100}):
        with pytest.raises(ValueError):
            service.create_source(SourceInput(provider='utxo',label='Invalid public input',config={'network':'digibyte',**config}))
