"""Litecoin by address through the keyless Esplora index (litecoinspace.org); a keyed Blockchair source stays on Blockchair."""
import httpx

from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from finsoft.ingestion.utxo import CHAIN_GENESIS as GENESIS

OWN = 'ltc1q' + 'q' * 38


def run(service, repository, job):
    for _ in range(8):
        service.step(job['id'])
        result = repository.job(job['id'])
        if result['status'] not in ('queued', 'running'):
            return result


def test_litecoin_address_history_reads_litecoinspace_with_genesis_check(tmp_path):
    hosts = set()

    def handle(request):
        hosts.add(request.url.host)
        path = request.url.path
        if path == '/api/blocks/tip/height':
            return httpx.Response(200, text='100')
        if path.startswith('/api/block-height/'):
            return httpx.Response(200, text=GENESIS['litecoin'] if path.endswith('/0') else 'f' * 64)
        if path == '/api/address/' + OWN:
            return httpx.Response(200, json={'address': OWN, 'chain_stats': {'tx_count': 1}})
        if path.endswith('/chain'):
            return httpx.Response(200, json=[{'txid': 'b' * 64, 'fee': 1000, 'vin': [],
                                              'vout': [{'scriptpubkey_address': OWN, 'value': 216864581}],
                                              'status': {'confirmed': True, 'block_height': 80, 'block_time': 1700000000}}])
        if path.endswith('/chain/' + 'b' * 64):
            return httpx.Response(200, json=[])
        raise AssertionError('Unexpected public route ' + path)
    repository = IngestionRepository(tmp_path / 'input.sqlite')
    service = IngestionService(repository, http_transport=httpx.MockTransport(handle))
    source = service.create_source(SourceInput(provider='utxo', label='Synthetic Litecoin', config={'network': 'litecoin', 'address': OWN}))
    result = run(service, repository, service.create_job(source['id'], JobInput()))
    assert result['status'] == 'completed_with_gaps' and hosts == {'litecoinspace.org'}
    assert repository.latest_values(source['id'], 'utxo_transaction')[0]['vout'][0]['value'] == 216864581


def test_litecoin_account_key_derives_addresses_locally(tmp_path):
    from embit import bip32
    from finsoft.ingestion.watch_only import derived_address
    xpub = bip32.HDKey.from_seed(bytes(range(32))).derive("m/49h/2h/0h").to_public().to_base58()
    config = {'network': 'litecoin', 'xpub': xpub, 'script_type': 'nested_segwit', 'gap_limit': 20}
    first = derived_address(config, 0, 0)
    asked = []

    def handle(request):
        path = request.url.path
        assert xpub not in str(request.url)
        if path == '/api/blocks/tip/height':
            return httpx.Response(200, text='100')
        if path.startswith('/api/block-height/'):
            return httpx.Response(200, text=GENESIS['litecoin'] if path.endswith('/0') else 'f' * 64)
        if path.startswith('/api/address/') and path.count('/') == 3:
            address = path.rsplit('/', 1)[1]
            asked.append(address)
            return httpx.Response(200, json={'address': address, 'chain_stats': {'tx_count': 0}})
        if path.endswith('/txs/chain'):
            return httpx.Response(200, json=[])
        raise AssertionError('Unexpected public route ' + path)
    repository = IngestionRepository(tmp_path / 'input.sqlite')
    service = IngestionService(repository, http_transport=httpx.MockTransport(handle))
    source = service.create_source(SourceInput(provider='utxo', label='Synthetic LTC account', config=config))
    job = service.create_job(source['id'], JobInput(request_limit=1000))
    for _ in range(400):
        service.step(job['id'])
        if repository.job(job['id'])['status'] not in ('queued', 'running'):
            break
    assert repository.job(job['id'])['status'] == 'completed_with_gaps'
    assert asked[0] == first and first.startswith('M') and len(asked) == 40     # 20 receive + 20 change, all unused
