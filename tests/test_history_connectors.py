"""Synthetic full-worker contracts: paging, discovery, precision and source guards."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from embit import bip32, networks
import httpx
import pytest

from finsoft.ingestion.domain import Fetch, IngestionError, Page, Record
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput
from finsoft.ingestion.solana import MAINNET_GENESIS, TOKEN_PROGRAMS
from finsoft.ingestion.transport import ProviderTransport
from finsoft.ingestion.utxo import derived_address
from finsoft.cardano_address import encode as cardano_encode, stake_address
from ingestion_fixtures import MemoryCredentials, INFURA_KEY, SyntheticProvider, ADDRESS, TX, block_hash

A = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
B = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
SOL = '1' * 32
TOKEN = '2' * 32
CLOSED = '4' * 32
SIG1 = '3' * 88
SIG2 = '4' * 88
TEZOS = 'tz1' + 'a' * 33
CARDANO = cardano_encode('addr', bytes([1]) + bytes([1])*28 + bytes([3])*28)
OTHER_ADA = cardano_encode('addr', bytes([1]) + bytes([2])*28 + bytes([3])*28)
STAKE = stake_address(CARDANO)
EXACT = '0.123456789012345678901234567890'


def setup(tmp_path, provider, config, handler):
    repository = IngestionRepository(tmp_path/'ingestion.sqlite')
    credentials = MemoryCredentials()
    service = IngestionService(repository, credentials, httpx.MockTransport(handler))
    source = service.create_source(SourceInput(provider=provider, label='Synthetic source', config=config))
    if provider == 'coinbase':
        secret = ec.generate_private_key(ec.SECP256R1()).private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()).decode()
        credentials.values[source['credential_id']] = {'api_key': 'organizations/synthetic/apiKeys/synthetic', 'api_secret': secret}
        repository.configured(source['credential_id'])
    elif provider == 'binance_us':
        credentials.values[source['credential_id']] = {'api_key': 'synthetic-read-key', 'api_secret': 'synthetic-read-secret'}
        repository.configured(source['credential_id'])
    elif provider in ('solana', 'infura'):
        credentials.values[source['credential_id']] = {'api_key': INFURA_KEY}
        repository.configured(source['credential_id'])
    return repository, service, source


def run(repository, service, source, max_steps=1500):
    job = service.create_job(source['id'], JobInput(request_limit=10000))
    for _ in range(max_steps):
        value = repository.job(job['id'])
        if value['status'] not in ('queued', 'running'):
            return value
        service.step(job['id'])
    pytest.fail('The synthetic history walk did not terminate')


def test_v1_migration_has_backup_and_preserves_existing_evidence(tmp_path):
    path = tmp_path/'old.sqlite'
    schema = Path(__file__).parents[1]/'backend/finsoft/ingestion/schema.sql'
    with sqlite3.connect(path) as db:
        db.executescript(schema.read_text())
        db.execute("INSERT INTO schema_migrations VALUES(1,'captured')")
        db.execute("INSERT INTO credentials VALUES('old','kraken','preserved',1,1234567890123456789)")
        db.execute("INSERT INTO payloads VALUES('hash',?,3,'application/octet-stream')", (b'\x00\xff\x01',))
    repository = IngestionRepository(path)
    with repository.connection() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2
        assert db.execute('SELECT last_nonce FROM credentials').fetchone()[0] == 1234567890123456789
        assert db.execute('SELECT body FROM payloads').fetchone()[0] == b'\x00\xff\x01'
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    backups = list(tmp_path.glob('old.sqlite.pre-v2-*.sqlite'))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 1
        assert db.execute('SELECT body FROM payloads').fetchone()[0] == b'\x00\xff\x01'
    IngestionRepository(path)
    assert len(list(tmp_path.glob('old.sqlite.pre-v2-*.sqlite'))) == 1


def test_index_fallback_never_treats_unsupported_network_as_empty():
    from finsoft.ingestion.evm_index import indexed_page
    requests = []
    def handle(request):
        requests.append(request)
        if 'blockscout' in request.url.host:
            return httpx.Response(503, json={'message': 'unavailable'})
        return httpx.Response(200, json={'status': '0', 'message': 'NOTOK', 'result': 'Unsupported chain'})
    transport = ProviderTransport({}, 20, lambda: 1, httpx.MockTransport(handle))
    source = {'config': {'network': 'ethereum', 'address': ADDRESS}}
    job = {'plan': {'ranges': {'indexed_transactions': [0, 100]}}}
    stream = {'name': 'indexed_transactions', 'cursor': {}}
    first = indexed_page(source, job, stream, transport)
    assert not first.done and first.cursor == {'engine': 'routescan'}
    final = indexed_page(source, job, {**stream, 'cursor': first.cursor}, transport)
    assert final.done and final.coverage_status == 'coverage_gap' and not final.checkpoint
    assert final.records[0].family == 'coverage_gap'


def test_index_cap_splits_both_halves_without_advancing_checkpoint():
    from finsoft.ingestion.evm_index import indexed_page
    source = {'config': {'network': 'ethereum', 'address': ADDRESS}}
    job = {'plan': {'ranges': {'indexed_tokens': [0, 100]}}}
    stream = {'name': 'indexed_tokens', 'cursor': {'engine': 'routescan', 'pending': [[0, 100]], 'page': 11, 'action': 1}}
    page = indexed_page(source, job, stream, None)
    assert not page.done and not page.records
    assert page.cursor['pending'] == [[0, 50], [51, 100]]
    assert page.cursor['action'] == 1  # A capped NFT walk must not restart ERC-20s.


def test_hyperliquid_saturated_timestamp_is_held():
    from finsoft.ingestion.hyperliquid import HyperliquidAdapter
    transport = ProviderTransport({}, 5, lambda: 1, httpx.MockTransport(
        lambda request: httpx.Response(200, json=[{'time': 123}] * 2000)))
    source = {'config': {'address': ADDRESS}}
    job = {'plan': {'ranges': {'fills': [0, 1]}}}
    with pytest.raises(IngestionError, match='non-pageable') as error:
        HyperliquidAdapter(None).page(source, job, {'name': 'fills', 'cursor': {'pending': [[123, 123]]}}, transport)
    assert error.value.code == 'range_limit'


def solana_handler(missing=False, wrong=False):
    def handle(request):
        p = json.loads(request.content)
        m, args = p['method'], p['params']
        if m == 'getGenesisHash': value = 'wrong-chain' if wrong else MAINNET_GENESIS
        elif m == 'getSlot': value = 100
        elif m == 'getBlock': value = {'blockhash': 'synthetic-finalized-hash'}
        elif m == 'getTokenAccountsByOwner':
            value = {'context': {'slot': 100}, 'value': [{'pubkey': TOKEN, 'account': {'data': {'parsed': {'info': {'owner': SOL}}}}}] if args[1]['programId'] == TOKEN_PROGRAMS[0] else []}
        elif m == 'getSignaturesForAddress':
            target, options = args
            values = [{'signature': SIG1, 'slot': 50, 'err': None}] if target == SOL else [{'signature': SIG2, 'slot': 49, 'err': {'InstructionError': [0, 'failed']}}, {'signature': SIG1, 'slot': 50, 'err': None}] if target == CLOSED else []
            value = [] if options.get('before') else values
        elif m == 'getTransaction':
            if missing and args[0] == SIG2: value = None
            else: value = {'slot': 50 if args[0] == SIG1 else 49, 'transaction': {'signatures': [args[0]], 'message': {'accountKeys': [SOL, CLOSED], 'instructions': []}},
                'meta': {'fee': 5000, 'err': None if args[0] == SIG1 else {'InstructionError': [0, 'failed']},
                         'preTokenBalances': [{'accountIndex': 1, 'owner': SOL, 'uiTokenAmount': {'amount': '1', 'decimals': 9, 'uiAmount': None}}], 'postTokenBalances': []}}
        elif m == 'getBalance': value = {'context': {'slot': 101}, 'value': 2**60+1}
        else: raise AssertionError('Unexpected Solana method')
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': p['id'], 'result': value})
    return handle


def test_solana_discovers_closed_token_accounts_to_fixed_point_and_keeps_failed_tx(tmp_path):
    repository, service, source = setup(tmp_path, 'solana', {'address': SOL}, solana_handler())
    assert run(repository, service, source)['status'] == 'completed'
    assert {r['address'] for r in repository.latest_values(source['id'], 'solana_token_account')} == {TOKEN, CLOSED}
    transactions = repository.latest_values(source['id'], 'solana_transaction')
    assert len(transactions) == 2 and any(r['meta']['err'] is not None for r in transactions)
    assert repository.latest_values(source['id'], 'solana_balance')[0]['value'] == 2**60+1
    assert len(repository.latest_values(source['id'], 'solana_scanned_address')) == 3


@pytest.mark.parametrize('wrong,missing,code', [(True,False,'wrong_network'), (False,True,'transaction_missing')])
def test_solana_does_not_finalize_wrong_network_or_missing_history(tmp_path, wrong, missing, code):
    repository, service, source = setup(tmp_path, 'solana', {'address': SOL}, solana_handler(missing, wrong))
    result = run(repository, service, source)
    assert result['status'] == 'blocked' and result['error_code'] == code
    assert 'transactions' not in repository.checkpoints(source['id'])


def test_bitcoin_public_key_stays_local_and_scans_both_branches_past_zero_balance(tmp_path):
    account = bip32.HDKey.from_seed(b'synthetic public derivation test only').derive('m/84h/0h/0h').to_public()
    xpub = account.to_base58()
    config = {'network': 'bitcoin', 'xpub': xpub, 'initial_index': 2, 'gap_limit': 20}
    first = derived_address(config, 0, 0)
    seen = set()
    def handle(request):
        assert xpub not in str(request.url) and xpub.encode() not in request.content
        path = request.url.path
        if path.endswith('/blocks/tip/height'): return httpx.Response(200, text='100')
        if '/block-height/' in path: return httpx.Response(200, text='a'*64)
        address = path.split('/address/')[1].split('/')[0]
        if '/txs/chain' not in path:
            seen.add(address)
            return httpx.Response(200, json={'address': address, 'chain_stats': {'tx_count': 1 if address == first else 0, 'funded_txo_sum': 100, 'spent_txo_sum': 100}})
        return httpx.Response(200, json=[{'txid': 'b'*64, 'fee': 1, 'status': {'confirmed': True, 'block_height': 10}}] if address == first and not path.endswith('b'*64) else [])
    repository, service, source = setup(tmp_path, 'utxo', config, handle)
    result = run(repository, service, source)
    assert result['status'] == 'completed_with_gaps'
    assert len(seen) == 42 and derived_address(config, 1, 19) in seen
    assert len(repository.latest_values(source['id'], 'utxo_transaction')) == 1
    with repository.connection() as db:
        assert xpub not in '\n'.join(r[0] for r in db.execute('SELECT request_json FROM fetches'))


def test_tezos_descending_operations_and_ascending_token_ids(tmp_path):
    def handle(request):
        path, p = request.url.path, dict(request.url.params)
        if path.endswith('/head'): value = {'chainId': 'NetXdQprcVkpaWU', 'chain': 'mainnet', 'level': 100, 'hash': 'head', 'synced': True}
        elif '/blocks/' in path: value = {'level': int(path.rsplit('/',1)[-1]), 'hash': 'head'}
        elif path.endswith('/operations'):
            last = int(p.get('lastId', 4)); value = [{'id': last-1, 'level': 20, 'hash': 'synthetic-operation', 'amount': EXACT}] if last > 2 else []
        elif path.endswith('/tokens/transfers'):
            last = int(p.get('id.gt', 0));value = [{'id': last+1, 'level': 20, 'from': {'address': TEZOS}, 'to': {'address': TEZOS}, 'amount': '123456789012345678901234567890'}] if last < 2 else []
        else: value = {'address': TEZOS, 'balance': 0}
        return httpx.Response(200, json=value)
    repository, service, source = setup(tmp_path, 'tezos', {'address': TEZOS}, handle)
    assert run(repository, service, source)['status'] == 'completed'
    assert len(repository.latest_values(source['id'], 'tezos_operation')) == 2
    assert len(repository.latest_values(source['id'], 'tezos_token_transfer')) == 2


def test_cardano_includes_empty_associated_addresses_and_transaction_details(tmp_path):
    def handle(request):
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path.endswith('/tip'): value = [{'block_no': 100}]
        elif path.endswith('/blocks'): value = [{'block_height':80,'hash':'d'*64}]
        elif path.endswith('/address_info'): value = [{'address': a, 'stake_address': STAKE, 'balance': '0'} for a in body['_addresses']]
        elif path.endswith('/account_addresses'):
            assert body['_empty'] is True and body['_first_only'] is False
            value = [{'stake_address': STAKE, 'addresses': [CARDANO, OTHER_ADA]}]
        elif path.endswith('/address_txs'): value = [] if request.url.params.get('offset') == '1' else [{'tx_hash': 'c'*64, 'block_height': 50}]
        elif path.endswith('/tx_info'):
            assert body['_inputs'] and body['_assets'] and body['_withdrawals']
            value = [{'tx_hash': h, 'block_height': 50, 'fee': EXACT, 'inputs': [], 'outputs': [], 'metadata': None} for h in body['_tx_hashes']]
        elif path.endswith('/account_rewards'): value = [{'stake_address': STAKE, 'rewards': [{'earned_epoch': 1, 'amount': EXACT}]}]
        else: raise AssertionError('Unexpected Koios read')
        return httpx.Response(200, json=value)
    repository, service, source = setup(tmp_path, 'cardano', {'address': CARDANO}, handle)
    result = run(repository, service, source)
    assert result['status'] == 'completed_with_gaps'
    assert len(repository.latest_values(source['id'], 'cardano_address_reference')) == 2
    assert len(repository.latest_values(source['id'], 'cardano_transaction')) == 1
    assert repository.latest_values(source['id'], 'cardano_transaction')[0]['fee'] == EXACT


@pytest.mark.parametrize('service,path,body', [('koios','/submit/tx',{}), ('hyperliquid','/exchange',{'type':'order','user':ADDRESS}),
    ('esplora','/tx',{}), ('blockchair','/bitcoin/push/transaction',{}), ('tzkt','/../accounts',None)])
def test_public_transports_reject_mutations_and_path_injection(service,path,body):
    calls = []
    transport = ProviderTransport({}, 20, lambda:'1', httpx.MockTransport(lambda r:calls.append(r)))
    with pytest.raises(ValueError): transport.public(service,path,body=body)
    assert calls == []


def test_public_evm_never_forwards_infura_credentials(tmp_path):
    calls = []
    def handle(request):
        calls.append(request)
        assert request.url.host == 'pacific-rpc.manta.network'
        assert 'authorization' not in request.headers and INFURA_KEY not in str(request.url)
        body = json.loads(request.content)
        return httpx.Response(200,json={'jsonrpc':'2.0','id':body['id'],'result':'0xa9'})
    transport = ProviderTransport({'api_key':INFURA_KEY,'api_secret':'synthetic-secret'},10,lambda:'1',httpx.MockTransport(handle))
    assert transport.rpc('manta-pacific','eth_chainId',[])[0] == '0xa9'
