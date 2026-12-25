"""Synthetic providers for deterministic tests; never used by the production CLI."""
import base64
import json
from urllib.parse import parse_qs

import httpx

from finsoft.ingestion.providers import TRANSFER

ADDRESS = '0x' + '11' * 20
TX = '0x' + '33' * 32
FAILED_TX = '0x' + '44' * 32
KEY = 'synthetic-key-for-local-verification'
SECRET = base64.b64encode(b'synthetic-kraken-secret-for-tests').decode()
INFURA_KEY = 'a1' * 16


def block_hash(height):
    return '0x' + f'{height:064x}'


class MemoryCredentials:
    def __init__(self):
        self.values = {}

    def get(self, reference):
        return self.values[reference]

    def configure(self, repository, source):
        if source['provider'] == 'coinbase':
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            self.values[source['credential_id']] = {'api_key': 'organizations/synthetic/apiKeys/synthetic',
                'api_secret': ec.generate_private_key(ec.SECP256R1()).private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()).decode()}
        else:
            self.values[source['credential_id']] = ({'api_key': KEY, 'api_secret': SECRET}
                if source['provider'] == 'kraken' else {'api_key': INFURA_KEY})
        repository.configured(source['credential_id'])


class SyntheticCryptoApis:
    """Independent mainnet-shaped data, never real chain/account evidence."""
    def __init__(self):
        self.registered = set()
        self.ready = True
        self.repeat = False
        self.changed = False
        self.wrong_address = False
        self.index_lag = False
        self.omit_has_more = False
        self.exact = '0.123456789012345678901234567890'

    def handle(self, request):
        path, parameters = request.url.path, dict(request.url.params)
        chain = path.split('/')[3]
        if path.startswith('/addresses-historical/manage/'):
            chain = path.split('/')[3]
            if request.method == 'POST':
                address = json.loads(request.content)['data']['item']['address']
                self.registered.add((chain, address))
                data = {'item': {'address': address, 'syncStatus': 'syncing'}}
                return httpx.Response(201, json={'apiVersion': '2024-12-12', 'data': data}, headers={'x-credits-consumed': '30'})
            rows = [{'address': address, 'blockchain': chain, 'network': 'mainnet', 'id': 'index-1',
                     'isActive': True, 'syncStatus': 'completed' if self.ready else 'syncing'}
                    for item_chain, address in sorted(self.registered) if item_chain == chain]
            data = {'items': rows, 'hasMore': False}
        elif path.startswith('/blocks/utxo/'):
            height = int(path.split('/')[-2]) if '/height/' in path else 100
            data = {'item': {'height': height, 'hash': ('f' * 64 if self.changed and height == 94 else f'{height:064x}')}}
        else:
            chain, address = path.split('/')[3], path.split('/')[5]
            unit = {'litecoin': 'LTC', 'bitcoin-cash': 'BCH', 'dash': 'DASH', 'zcash': 'ZEC'}[chain]
            if path.endswith('/statistics'):
                data = {'item': {'address': address, 'blockHeight': 50 if self.index_lag else 100,
                                 'blockTimestamp': 1700000000, 'transactionCounts': {'incoming': 2, 'outgoing': 0}}}
            elif path.endswith('/balance'):
                data = {'item': {'confirmedBalance': {'amount': self.exact, 'unit': unit, 'denomination': 1}}}
            else:
                second = bool(parameters.get('startingAfter'))
                number = 1 if not second or self.repeat else 2
                row = {'hash': str(number) * 64, 'id': str(number) * 64, 'timestamp': 1500000000 + number,
                       'minedInBlock': {'height': 90 + number, 'hash': f'{90 + number:064x}'},
                       'fee': {'amount': '0.00000001', 'unit': unit}, 'inputs': [],
                       'outputs': [{'addresses': ['unrelated' if self.wrong_address else address],
                                    'value': {'amount': self.exact, 'unit': unit}}]}
                data = {'items': [row], 'hasMore': not second,
                        'nextStartingAfter': 'next-page' if not second else None}
                if self.omit_has_more:
                    del data['hasMore']
        return httpx.Response(200, json={'apiVersion': '2024-12-12', 'data': data}, headers={'x-credits-consumed': '30'})


class SyntheticProvider:
    def __init__(self):
        self.calls = []
        self.height = 12
        self.changed = False
        self.log_limit = False
        self.repeat_cursor = False
        self.missing_receipt = False
        self.transient = 0
        self.ledger_amount = '0.123456789012345678901234567890'
        self.cryptoapis = SyntheticCryptoApis()

    def handle(self, request):
        self.calls.append(request)
        if request.url.host == 'node.deso.org':
            from finsoft.ingestion.deso_wire import MAINNET_GENESIS
            p = json.loads(request.content)
            if request.url.path == '/api/v1/node-info':
                value = dict(DeSoStatus=dict(State='FULLY_CURRENT', LatestTxIndexHeight=12, LatestBlockHeight=12))
            elif request.url.path == '/api/v1/block':
                height = p['Height']
                value = dict(Header=dict(Height=height, BlockHashHex=MAINNET_GENESIS if height == 0 else f'{height:064x}', TstampSecs=1611000000+height))
            elif request.url.path == '/api/v1/transaction-info':
                value = dict(Transactions=[], LastPublicKeyTransactionIndex=0)
            elif request.url.path == '/api/v1/balance':
                value = dict(ConfirmedBalanceNanos=0, UnconfirmedBalanceNanos=0)
            else:
                assert request.url.path == '/api/v0/get-users-stateless'
                value = dict(UserList=[dict(PublicKeyBase58Check=p['PublicKeysBase58Check'][0], BalanceNanos=0, UsersYouHODL=[])])
            return httpx.Response(200, json=value)
        if request.url.host == 'rest.cryptoapis.io':
            return self.cryptoapis.handle(request)
        if self.transient:
            self.transient -= 1
            return httpx.Response(503, content=b'{"error":"try later"}')
        if request.url.host == 'api.tzkt.io':
            path, params = request.url.path, dict(request.url.params)
            if path.endswith('/head'):
                value = {'chainId': 'NetXdQprcVkpaWU', 'chain': 'mainnet', 'level': 100, 'hash': 'synthetic-tezos-head', 'synced': True}
            elif '/blocks/' in path:
                value = {'level': int(path.rsplit('/', 1)[-1]), 'hash': 'synthetic-confirmed-tezos-head'}
            elif path.endswith('/operations'):
                value = [] if params.get('lastId') else [{'id': 1, 'level': 20, 'amount': self.ledger_amount, 'fee': '0', 'hash': 'synthetic-tezos-operation'}]
            elif path.endswith('/tokens/transfers'):
                value = []
            else:
                value = {'address': path.rsplit('/', 1)[-1], 'balance': 0}
            return httpx.Response(200, json=value)
        if request.url.host == 'api.blockchair.com':
            assert request.url.params.get('key') == INFURA_KEY
            path, params = request.url.path, dict(request.url.params)
            if path.endswith('/stats'):
                value = {'data': {'blocks': 1000}, 'context': {'state': 999}}
            elif '/dashboards/transaction/' in path:
                tx = path.rsplit('/', 1)[-1]
                value = {'data': {tx: {'transaction': {'block_id': 900}, 'inputs': [], 'outputs': [{'value': self.ledger_amount}]}}}
            else:
                address = path.rsplit('/', 1)[-1]
                value = {'data': {address: {'address': {'balance': self.ledger_amount}, 'transactions': [] if params.get('offset') == '1' else ['b'*64]}}}
            return httpx.Response(200, json=value)
        if request.url.host == 'api.coinbase.com':
            identifier = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
            path, params = request.url.path, dict(request.url.params)
            if path == '/v2/accounts':
                value = {'data': [{'id': identifier, 'name': 'Synthetic account', 'balance': {'amount': self.ledger_amount}}], 'pagination': {'next_uri': None}}
            elif path.endswith('/transactions'):
                value = {'data': [] if params.get('starting_after') else [{'id': 'coinbase-t1', 'amount': {'amount': self.ledger_amount}, 'memo': None}],
                         'pagination': {'next_uri': None if params.get('starting_after') else path + '?starting_after=done'}}
            elif path.endswith('/fills'):
                value = {'fills': [] if params.get('cursor') else [{'entry_id': 'fill-1', 'price': self.ledger_amount, 'size': '1'}], 'cursor': '' if params.get('cursor') else 'done'}
            else:
                raise AssertionError('Unexpected Coinbase read')
            return httpx.Response(200, json=value)
        if request.url.host == 'api.kraken.com':
            parameters = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            method = request.url.path.rsplit('/', 1)[-1]
            if method == 'Balance':
                result = {'XXBT': '1.000000000000000001', 'ETH.S': '0.00000001'}
            elif method == 'Ledgers':
                row = {'asset': 'XETH', 'type': 'trade', 'amount': self.ledger_amount,
                       'fee': '0.000000000000000000001', 'balance': '9.000000000000000000001', 'memo': None}
                rows = {'L1': row, 'L2': {'asset': 'ZUSD', 'amount': '-12.3400', 'fee': '0.0100'}}
                if parameters.get('cursor'):
                    rows = {'L2': rows['L2'], 'L3': {'asset': 'XETH', 'amount': '0.001', 'fee': '0'}}
                following = 'second-page' if not parameters.get('cursor') or self.repeat_cursor else None
                result = {'ledger': rows, 'count': None, 'cursor': {'next': following}}
            elif method == 'TradesHistory':
                result = {'trades': {'T1': {'cost': '12.3400', 'vol': self.ledger_amount,
                          'price': '100.00000001', 'fee': '0.0100', 'ledgers': ['L1', 'L2']}}, 'cursor': {'next': None}}
            else:
                raise AssertionError('Unexpected or mutating Kraken endpoint')
            return httpx.Response(200, json={'error': [], 'result': result})
        assert request.url.host in ('mainnet.infura.io', 'base-mainnet.infura.io')
        payload = json.loads(request.content)
        if isinstance(payload, list):
            responses = [json.loads(self.handle(httpx.Request(request.method, request.url,
                headers=request.headers, content=json.dumps(call))).content) for call in payload]
            return httpx.Response(200, json=list(reversed(responses)))
        method, parameters = payload['method'], payload['params']
        if method == 'eth_chainId':
            result = '0x1' if request.url.host == 'mainnet.infura.io' else '0x2105'
        elif method == 'eth_getBlockByNumber':
            height = self.height if parameters[0] == 'finalized' else int(parameters[0], 16)
            value = block_hash(height)
            if self.changed and height == 12:
                value = '0x' + 'ff' * 32
            transactions = []
            if not parameters[1] and height == 11:
                transactions = [TX, FAILED_TX]
            if parameters[1] and height == 11:
                transactions = [{'hash': FAILED_TX, 'from': ADDRESS, 'to': ADDRESS, 'blockHash': value,
                                 'blockNumber': hex(height), 'value': '0x1', 'transactionIndex': '0x0'}]
            result = {'number': hex(height), 'hash': value, 'transactions': transactions, 'timestamp': '0x65000000'}
        elif method == 'eth_getLogs':
            first, last = int(parameters[0]['fromBlock'], 16), int(parameters[0]['toBlock'], 16)
            if self.log_limit and last > first:
                return httpx.Response(200, json={'jsonrpc': '2.0', 'id': payload['id'],
                                                'error': {'code': -32005, 'message': 'query returned too many results'}})
            topic = '0x' + ADDRESS[2:].rjust(64, '0')
            result = [{'transactionHash': TX, 'blockNumber': '0xb', 'blockHash': block_hash(11),
                       'logIndex': '0x0', 'removed': False, 'address': '0x'+'22'*20,
                       'topics': [TRANSFER, topic, topic], 'data': '0x'+'01'*32}] if first <= 11 <= last else []
            query = parameters[0]
            result = [row for row in result if (not query.get('address') or query['address'] == row['address'])
                and all(wanted is None or i < len(row['topics']) and row['topics'][i] in (wanted if isinstance(wanted, list) else [wanted])
                        for i, wanted in enumerate(query['topics']))]
        elif method == 'eth_getTransactionByHash':
            result = {'hash': parameters[0], 'from': ADDRESS, 'to': ADDRESS, 'value': '0x0', 'input': '0x',
                      'blockNumber': '0xb', 'blockHash': block_hash(11), 'transactionIndex': '0x0',
                      'chainId': '0x1' if request.url.host == 'mainnet.infura.io' else '0x2105'}
        elif method == 'eth_getTransactionReceipt':
            result = None if self.missing_receipt else {'transactionHash': parameters[0], 'blockNumber': '0xb',
                'blockHash': block_hash(11), 'status': '0x0' if parameters[0] == FAILED_TX else '0x1', 'gasUsed': '0x5208',
                'effectiveGasPrice': '0x100000000000000001', 'logs': []}
            if result is not None:
                result.update({'from': ADDRESS, 'to': ADDRESS})
            if result is not None and request.url.host == 'base-mainnet.infura.io':
                result['l1Fee'] = '0x2'
        elif method == 'eth_getBalance':
            result = hex(2**200 + 1)
        elif method == 'eth_getCode':
            result = '0x6000' if parameters[0] == '0x'+'22'*20 else '0x'
        elif method == 'eth_call':
            assert parameters[0]['to'] == '0x'+'22'*20
            assert parameters[1].startswith('0x')
            if parameters[0]['data'] == '0x313ce567':
                result = '0x'+format(6,'064x')
            else:
                assert parameters[0]['data'] == '0x70a08231'+'0'*24+ADDRESS[2:]
                result = '0x'+format(2**256-1,'064x')
        elif method == 'eth_getTransactionCount':
            result = '0x2'
        elif method == 'trace_filter':
            first, last = int(parameters[0]['fromBlock'], 16), int(parameters[0]['toBlock'], 16)
            result = [{'transactionHash': FAILED_TX, 'blockNumber': 11, 'blockHash': block_hash(11),
                       'traceAddress': [], 'action': {'from': ADDRESS, 'to': ADDRESS, 'value': '0x1'},
                       'error': 'Reverted', 'type': 'call'}] if first <= 11 <= last and not parameters[0]['after'] else []
        else:
            raise AssertionError('Unexpected or mutating RPC method')
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': payload['id'], 'result': result})
