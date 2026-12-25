"""Bitcoin Cash through the keyless Haskoin index: an account key's addresses are derived locally and asked about in
batches; the key itself is never sent; transactions keep exact satoshi values and decode like any UTXO chain."""
from decimal import Decimal

from embit import bip32
import httpx
import pytest

from finsoft.feeds.chains import decode
from finsoft.ingestion.haskoin import GENESIS
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from finsoft.ingestion.watch_only import derived_address

XPUB = bip32.HDKey.from_seed(bytes(range(32))).derive("m/44h/145h/0h").to_public().to_base58()
CONFIG = {'network': 'bitcoin_cash', 'xpub': XPUB, 'script_type': 'legacy', 'gap_limit': 20}
USED = derived_address(CONFIG, 0, 3)
OTHER = derived_address(CONFIG, 1, 50)          # outside the scanned range: someone else
TX = 'c' * 64


class Haskoin:
    def __init__(self):
        self.requests, self.balance_batches = [], []

    def handle(self, request):
        self.requests.append(str(request.url))
        assert request.url.host == 'api.haskoin.com' and request.method == 'GET'
        path, query = request.url.path, request.url.params
        if path == '/bch/block/height/0':
            return httpx.Response(200, json=[{'height': 0, 'hash': GENESIS}])
        if path.startswith('/bch/block/height/'):
            height = int(path.rsplit('/', 1)[1])
            return httpx.Response(200, json=[{'height': height, 'hash': 'e' * 64}])
        if path == '/bch/block/best':
            return httpx.Response(200, json={'height': 106, 'hash': 'f' * 64})
        if path == '/bch/address/balances':
            batch = query['addresses'].split(',')
            self.balance_batches.append(batch)
            return httpx.Response(200, json=[{'address': a, 'confirmed': 0, 'txs': 1 if a == USED else 0} for a in batch])
        if path == '/bch/address/transactions':
            assert query['addresses'] == USED
            rows = [{'txid': TX, 'block': {'height': 90}}, {'txid': 'd' * 64, 'block': {'height': 105}}]   # the second is past the pin
            return httpx.Response(200, json=rows if query['offset'] == '0' else [])
        if path == '/bch/transaction/' + TX:
            return httpx.Response(200, json={'txid': TX, 'block': {'height': 90}, 'time': 1700000000, 'fee': 226,
                                             'inputs': [{'address': OTHER, 'value': 123456789012}],
                                             'outputs': [{'address': USED, 'value': 123456788786}]})
        raise AssertionError('Unexpected route ' + str(request.url))


def run(service, repository, job):
    for _ in range(30):
        service.step(job['id'])
        result = repository.job(job['id'])
        if result['status'] not in ('queued', 'running'):
            return result


def test_account_key_discovery_in_batches_keeps_the_key_local(tmp_path):
    index = Haskoin()
    repository = IngestionRepository(tmp_path / 'input.sqlite')
    service = IngestionService(repository, http_transport=httpx.MockTransport(index.handle))
    source = service.create_source(SourceInput(provider='utxo', label='Synthetic BCH account', config=CONFIG))
    result = run(service, repository, service.create_job(source['id'], JobInput()))
    assert result['status'] == 'completed_with_gaps'
    assert not any(XPUB in url for url in index.requests)
    # receive 0-19 (one used), receive 20-39 (none: the gap), change 0-19 (none)
    assert [len(b) for b in index.balance_batches] == [20, 20, 20] and USED in index.balance_batches[0]
    stored = repository.latest_values(source['id'], 'utxo_transaction')
    assert [t['txid'] for t in stored] == [TX] and stored[0]['outputs'][0]['value'] == 123456788786
    seen = {r['address'] for r in repository.latest_values(source['id'], 'utxo_address')}
    assert len(seen) == 60 and USED in seen


def test_single_address_and_decoding(tmp_path):
    index = Haskoin()
    repository = IngestionRepository(tmp_path / 'input.sqlite')
    service = IngestionService(repository, http_transport=httpx.MockTransport(index.handle))
    source = service.create_source(SourceInput(provider='utxo', label='Synthetic BCH address', config={'network': 'bitcoin_cash', 'address': USED}))
    result = run(service, repository, service.create_job(source['id'], JobInput()))
    assert result['status'] == 'completed_with_gaps' and index.balance_batches == [[USED]]
    tx = repository.latest_values(source['id'], 'utxo_transaction')[0]
    out = decode([('utxo_transaction', tx)], 'bitcoin_cash', {USED}, 'w', 's', TX)
    assert [(m.asset, m.quantity) for m in out.movements] == [('BCH', Decimal('1234.56788786'))]


def test_extended_keys_are_validated_and_never_sent():
    from finsoft.ingestion.configuration import UtxoConfig
    from finsoft.ingestion.haskoin import _joined
    with pytest.raises(ValueError):
        _joined([XPUB])                                           # only addresses go to the index
    with pytest.raises(ValueError):
        UtxoConfig.model_validate({'network': 'bitcoin_cash', 'xpub': XPUB, 'script_type': 'native_segwit'})
    with pytest.raises(ValueError):
        UtxoConfig.model_validate({'network': 'dash', 'xpub': XPUB})   # Blockchair coins: addresses only
