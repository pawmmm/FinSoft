"""Fixed-host queries and address indexing. Secrets never enter saved metadata."""
import base64
import hashlib
import json
import logging
import re
import time
from urllib.parse import quote, urlencode

import httpx

# HTTPX's INFO request log includes Infura's project-key URL. Never emit it.
logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('httpcore').setLevel(logging.WARNING)

from .domain import Fetch, IngestionError, LogQueryUnavailable, NETWORKS


def reject_constant(value):
    raise ValueError('Non-finite JSON number')




class ProviderTransport:
    def __init__(self, secrets, budget, nonce, http_transport=None, throttle=None, *, log_batch_size=16, feedback=None, evm_rpc_id_offset=0):
        if type(log_batch_size) is not int or not 1 <= log_batch_size <= 16:
            raise ValueError('Log batches must contain between one and sixteen reads')
        self.secrets, self.budget, self.nonce = secrets, budget, nonce
        self.http_transport, self.throttle = http_transport, throttle
        self.log_batch_size = log_batch_size
        if type(evm_rpc_id_offset) is not int or not 0 <= evm_rpc_id_offset <= 1_000_000:
            raise ValueError('A bounded integer EVM RPC correlation offset is required')
        self.evm_rpc_id_offset = evm_rpc_id_offset
        self.feedback = feedback
        self.fetches = []

    def request(self, url, metadata, *, headers=None, content=None, params=None, authorize=None, http_method='POST', allow_list=False, response_text=False, response_bytes=False, expected_statuses=(200,), observe_credits=False):
        if response_text and response_bytes:
            raise ValueError('Choose one explicit response representation')
        for attempt in range(3):
            if len(self.fetches) >= self.budget:
                raise IngestionError('request_budget', 'This batch reached its request budget. Resume to continue from the saved page.')
            attempt_metadata = dict(metadata)
            if self.throttle:
                pacing = self.throttle(metadata)
                if isinstance(pacing, dict):
                    attempt_metadata['local_pacing'] = pacing
            if authorize:
                headers, content = authorize()
            try:
                with httpx.Client(transport=self.http_transport, trust_env=False, follow_redirects=False, timeout=15) as client:
                    with client.stream(http_method, url, headers=headers, content=content, params=params) as response:
                        chunks, size = [], 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > 16 * 1024 * 1024:
                                self.fetches.append(Fetch(attempt_metadata, b'', response.status_code, 'application/octet-stream'))
                                raise IngestionError('response_large', 'Provider response exceeded the local size limit. Use a smaller query range.')
                            chunks.append(chunk)
                        body, status = b''.join(chunks), response.status_code
                        content_type = response.headers.get('content-type', 'application/json').split(';')[0]
                        fetch_metadata = dict(attempt_metadata)
                        if observe_credits:
                            credits = response.headers.get('x-credits-consumed', '')
                            if re.fullmatch(r'[0-9]{1,12}', credits):
                                fetch_metadata['response_credits_consumed'] = int(credits)
            except httpx.HTTPError:
                self.fetches.append(Fetch(attempt_metadata, b'', 0, 'application/octet-stream'))
                if attempt < 2:
                    time.sleep(2 ** attempt if self.http_transport is None else 0)
                    continue
                raise IngestionError('network_error', 'The provider could not be reached. No cursor was advanced.', True) from None
            # A provider error must not echo an authentication secret into local evidence.
            sensitive = list(self.secrets.values()) + [value for name, value in (headers or {}).items()
                if name.lower() in ('api-key', 'api-sign', 'authorization', 'x-mbx-apikey')]
            sensitive += [value for name, value in (params or {}).items() if name.lower() == 'signature']
            if 'key' in (params or {}):
                sensitive += [quote(value, safe='') for value in self.secrets.values() if isinstance(value, str)]
            sensitive += [value.split(' ', 1)[1] for value in sensitive
                          if isinstance(value, str) and value.startswith(('Basic ', 'Bearer '))]
            sensitive += [json.dumps(value)[1:-1] for value in sensitive
                          if isinstance(value, str) and ('\n' in value or '\r' in value)]
            if any(isinstance(secret, str) and len(secret) >= 8 and secret.encode() in body for secret in sensitive):
                self.fetches.append(Fetch(attempt_metadata, b'', status, 'application/octet-stream'))
                raise IngestionError('credential_echo', 'A provider response contained credential material and was not stored.')
            index = len(self.fetches)
            self.fetches.append(Fetch(fetch_metadata, body, status, content_type))
            if status == 429 and self.feedback:
                self.feedback(metadata, 'rate_limited')
            # 430: Blockchair's temporary IP blacklist after too many keyless requests
            if status in (429, 430) or 500 <= status <= 599:
                if attempt < 2:
                    time.sleep(2 ** attempt if self.http_transport is None else 0)
                    continue
                raise IngestionError('provider_busy', 'The provider is rate limited or unavailable. Resume later; the saved cursor is unchanged.', True)
            if status not in expected_statuses:
                raise IngestionError('provider_http', 'The provider rejected this request. Check local credentials and provider access.')
            if response_bytes:
                return body, index
            if response_text:
                try:
                    return body.decode('utf-8').strip(), index
                except UnicodeError:
                    raise IngestionError('invalid_response', 'The provider returned invalid text.') from None
            try:
                value = json.loads(body, parse_float=str, parse_constant=reject_constant)
            except (ValueError, UnicodeError):
                raise IngestionError('invalid_response', 'The provider returned an invalid JSON response.') from None
            if not isinstance(value, dict) and not (allow_list and isinstance(value, list)):
                raise IngestionError('invalid_response', 'The provider returned an unexpected response shape.')
            if self.feedback and metadata.get('provider') == 'infura':
                responses = value if isinstance(value, list) else [value]
                if any(self._rpc_busy(row) or isinstance(row, dict) and self._rpc_busy(row.get('error')) for row in responses):
                    self.feedback(metadata, 'rate_limited')
                elif responses and all(isinstance(row, dict) and 'result' in row and not row.get('error') for row in responses):
                    self.feedback(metadata, 'success')
            return value, index

    def publicnode_base(self, method, parameters):
        from .credentials import validate_secret
        key = validate_secret('publicnode', self.secrets)['api_key']
        if not (method == 'eth_chainId' and parameters == [] or method == 'trace_transaction'
                and isinstance(parameters, list) and len(parameters) == 1
                and isinstance(parameters[0], str) and re.fullmatch(r'0x[0-9a-fA-F]{64}', parameters[0])):
            raise ValueError('PublicNode access is limited to Base mainnet identity and a known transaction trace')
        identifier = len(self.fetches)+1
        value, index = self.request('https://base-rpc.publicnode.com/' + key,
            {'provider': 'publicnode', 'network': 'base', 'method': method, 'parameters': parameters},
            headers={'Content-Type': 'application/json'},
            content=json.dumps({'jsonrpc': '2.0', 'id': identifier, 'method': method, 'params': parameters}))
        return self._rpc_result(value, identifier, method), index

    def cryptoapis(self, path, parameters=None, *, index_address=None):
        from .cryptoapis_http import API_VERSION, endpoint
        parameters = {} if parameters is None else dict(parameters)
        url, method, body = endpoint(path, parameters, index_address)
        metadata = {'provider': 'cryptoapis', 'method': method, 'path': path,
                    'parameters': parameters, 'api_version': API_VERSION}
        if body is not None:
            metadata['body'] = body
        try:
            value, index = self.request(url, metadata,
                headers={'X-API-Key': self.secrets['api_key'], 'X-API-Version': API_VERSION,
                         'Accept': 'application/json', 'Content-Type': 'application/json'},
                content=json.dumps(body) if body is not None else None, params=parameters,
                http_method=method, expected_statuses=(200, 201, 409) if method == 'POST' else (200,),
                observe_credits=True)
        except IngestionError as error:
            if error.code == 'provider_http' and self.fetches:
                status = self.fetches[-1].status
                if status in (401, 403):
                    raise IngestionError('cryptoapis_access', 'Crypto APIs denied access. Check the saved API key, paid mainnet history access and key restrictions.') from None
                if status == 402:
                    raise IngestionError('cryptoapis_credits', 'Crypto APIs reported insufficient credits. The saved history cursor is unchanged.') from None
            raise
        if value.get('apiVersion') != API_VERSION:
            raise IngestionError('api_version', 'Crypto APIs returned an unexpected API version. History coverage is held for review.')
        if value.get('error'):
            if method == 'POST' and isinstance(value['error'], dict) and value['error'].get('code') == 'already_exists':
                return value, index
            raise IngestionError('cryptoapis_rejected', 'Crypto APIs rejected this address-history query. Review the preserved provider response locally.')
        if self.fetches[index].status == 409 or not isinstance(value.get('data'), dict):
            raise IngestionError('invalid_response', 'Crypto APIs omitted its expected data envelope.')
        return value['data'], index







    def rpc(self, network, method, parameters):
        if method not in {'eth_chainId', 'eth_getBlockByNumber', 'eth_getLogs', 'trace_filter',
                          'eth_getBalance', 'eth_getCode', 'eth_getTransactionCount', 'eth_getTransactionReceipt',
                          'eth_getTransactionByHash', 'debug_traceTransaction', 'eth_call'}:
            raise ValueError('Only read-only RPC methods are permitted')
        if method == 'eth_call' and (not isinstance(parameters, list) or len(parameters) != 2
                or not isinstance(parameters[0], dict) or set(parameters[0]) != {'to', 'data'}
                or not re.fullmatch(r'0x[0-9a-fA-F]{40}', str(parameters[0]['to']))
                or not re.fullmatch(r'0x(?:313ce567|70a08231' + '0'*24 + r'[0-9a-fA-F]{40})', str(parameters[0]['data']))
                or not re.fullmatch(r'0x[0-9a-fA-F]{1,16}', str(parameters[1]))):
            raise ValueError('Only token decimals and balance reads are permitted')
        if method == 'debug_traceTransaction':
            valid = isinstance(parameters,list) and len(parameters)==2 and re.fullmatch(r'0x[0-9a-fA-F]{64}',str(parameters[0]))
            options = parameters[1] if valid else None
            storage = (options=={'tracer':'prestateTracer','tracerConfig':{'diffMode':True},'timeout':'10s'}
                and type(options['tracerConfig']['diffMode']) is bool)
            if not valid or not (options=={'tracer':'callTracer','timeout':'10s'} or storage):
                raise ValueError('Only the bounded native call or storage-difference tracer is permitted')
        finality = (NETWORKS[network].get('finality_rpc')
                    if method == 'eth_getBlockByNumber' and parameters == ['finalized', False] else None)
        public_override = finality or (NETWORKS[network].get('trace_rpc') if method == 'debug_traceTransaction' else None)
        url, headers = ((public_override, {'Content-Type': 'application/json'}) if public_override else self._rpc_connection(network))
        # A known transaction hash has a stronger receipt/full-block alternative
        # at the adapter boundary. Other temporary RPC service errors get bounded
        # retries here, including HTTP-200 error envelopes. HTTP retries already
        # belong to request(); do not multiply them by catching its exceptions.
        attempts = 1 if method == 'eth_getTransactionByHash' else 3
        for attempt in range(attempts):
            identifier = self.evm_rpc_id_offset + len(self.fetches) + 1
            body = json.dumps({'jsonrpc': '2.0', 'id': identifier, 'method': method, 'params': parameters})
            value, index = self.request(url,
                {'provider': 'evm_public' if public_override or NETWORKS[network].get('public_rpc') else 'infura',
                 'network': network, 'method': method, 'parameters': parameters},
                headers=headers, content=body)
            try:
                return self._rpc_result(value, identifier, method), index
            except IngestionError as error:
                if (error.code == 'provider_busy' and method == 'eth_getLogs'
                        and self._rpc_temporary(value.get('error')) and attempt == attempts-1):
                    raise LogQueryUnavailable() from None
                if (error.code != 'provider_busy' or not (self._rpc_temporary(value.get('error'))
                        or self._rpc_busy(value.get('error')))
                        or attempt == attempts-1):
                    raise
                time.sleep(2**attempt if self.http_transport is None else 0)

    def _rpc_connection(self, network):
        public_url = NETWORKS[network].get('public_rpc'); key = self.secrets.get('api_key', '')
        if not public_url and not re.fullmatch(r'[A-Za-z0-9_-]{16,256}', key):
            raise IngestionError('credentials_invalid', 'The local Infura project key has an invalid format.')
        headers = {'Content-Type': 'application/json'}
        if not public_url and self.secrets.get('api_secret'):
            headers['Authorization'] = 'Basic ' + base64.b64encode((key+':'+self.secrets['api_secret']).encode()).decode()
        return public_url or 'https://' + NETWORKS[network]['host'] + '/v3/' + key, headers

    @staticmethod
    def _rpc_busy(error):
        return isinstance(error,dict) and any(text in str(error.get('message','')).lower()
            for text in ('too many requests','rate limit','credits per second'))

    @staticmethod
    def _rpc_temporary(error):
        return (isinstance(error, dict) and error.get('code') == -32603
                and str(error.get('message', '')).lower() in ('service temporarily unavailable', 'internal error'))

    @staticmethod
    def _rpc_result(value, identifier, method):
        if (not isinstance(value, dict) or type(value.get('id')) is not int
                or value['id'] != identifier or value.get('jsonrpc') != '2.0'):
            raise IngestionError('invalid_response', 'RPC response identity does not match the request.')
        if value.get('error'):
            error = value['error']
            message = str(error.get('message', '')).lower() if isinstance(error, dict) else ''
            if ProviderTransport._rpc_busy(error):
                raise IngestionError('provider_busy','The RPC provider is rate limited. The saved page remains unchanged.',True)
            if ProviderTransport._rpc_temporary(error):
                raise IngestionError('provider_busy','The RPC service is temporarily unavailable. The saved page remains unchanged.',True)
            if isinstance(error, dict) and (error.get('code') == -32005 or 'too many results' in message
                    or 'query timeout' in message or method == 'eth_getLogs' and (
                        error.get('code') == -32602 and re.fullmatch(
                            r'(?:range [0-9]+ exceeds limit of [0-9]+|exceed maximum block range [1-9][0-9]*)', message)
                        or error.get('code') == -32614 and re.fullmatch(
                            r'eth_getlogs is limited to a (?:[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+) range', message))):
                raise IngestionError('range_limit', 'The provider requires a smaller block range.')
            raise IngestionError('rpc_rejected', 'Infura rejected the method or historical query. Check network, archive/trace access and project limits.')
        if 'result' not in value:
            raise IngestionError('invalid_response', 'RPC response is missing its result.')
        return value['result']

    def rpc_logs_batch(self, network, queries):
        """At most 16 fixed read calls, each spanning at most 10,000 blocks.

        A saved fetch is one HTTP attempt, with all RPC calls in its provenance.
        Match responses by ID rather than server order; any failed call holds the
        complete page. Smaller sends still return only after every query succeeds.
        JSON-RPC specification section 6 defines the multi-call batch form.
        """
        if not isinstance(queries, list) or not 1 <= len(queries) <= 16:
            raise ValueError('A bounded list of log reads is required')
        def valid_topic(value):
            return value is None or isinstance(value, str) and re.fullmatch(r'0x[0-9a-fA-F]{64}', value)
        for query in queries:
            if (not isinstance(query, dict) or set(query) not in ({'address','fromBlock','toBlock','topics'}, {'fromBlock','toBlock','topics'})
                    or 'address' in query and not re.fullmatch(r'0x[0-9a-fA-F]{40}', str(query['address']))):
                raise ValueError('Only bounded address/event log queries may be batched')
            if (not all(re.fullmatch(r'0x[0-9a-fA-F]{1,16}', str(query[k])) for k in ('fromBlock','toBlock'))
                    or not 0 <= int(query['toBlock'],16)-int(query['fromBlock'],16) < 10000
                    or not isinstance(query['topics'], list) or not 1 <= len(query['topics']) <= 4
                    or any(not (isinstance(topic, list) and 1 <= len(topic) <= 128 and all(t is not None and valid_topic(t) for t in topic)
                                or valid_topic(topic)) for topic in query['topics'])):
                raise ValueError('Only bounded address/event log queries may be batched')
            if 'address' not in query and (query['topics'][0] is None
                    or not any(topic is not None for topic in query['topics'][1:])):
                raise ValueError('An all-contract log query requires event and wallet filters')
        if self.log_batch_size == 1:
            # Infura's live service uses individual reads: a twelve-log batch
            # bursts 3,060 estimated credits regardless of earlier reservations.
            # Preserve each response's own fetch index. A later failure returns
            # no partial page; the repository retains attempts and its cursor.
            return [self.rpc(network, 'eth_getLogs', [query]) for query in queries]
        if len(queries) > self.log_batch_size:
            results = []
            for start in range(0, len(queries), self.log_batch_size):
                results.extend(self.rpc_logs_batch(network, queries[start:start+self.log_batch_size]))
            return results
        calls = [{'jsonrpc':'2.0','id':self.evm_rpc_id_offset+i+1,'method':'eth_getLogs','params':[query]} for i,query in enumerate(queries)]
        url, headers = self._rpc_connection(network)
        for attempt in range(3):
            values, index = self.request(url, {'provider':'evm_public' if NETWORKS[network].get('public_rpc') else 'infura',
                'network':network,'method':'eth_getLogs_batch','rpc_calls':len(calls),'calls':calls},
                headers=headers,content=json.dumps(calls),allow_list=True)
            try:
                # Some gateways return bare, unnumbered rate errors for every
                # call. They cannot be mapped to successful results or used to
                # advance a cursor, but the rate hold itself is unambiguous.
                if isinstance(values,list) and any(self._rpc_busy(value) or self._rpc_temporary(value) for value in values):
                    raise IngestionError('provider_busy','The RPC provider is rate limited or temporarily unavailable. The saved page remains unchanged.',True)
                if (not isinstance(values, list) or len(values) != len(calls)
                        or any(not isinstance(value, dict) or type(value.get('id')) is not int for value in values)
                        or {value['id'] for value in values} != {call['id'] for call in calls}):
                    raise IngestionError('invalid_response', 'RPC batch responses are missing, repeated or unrelated.')
                by_id = {value['id']:value for value in values}
                return [(self._rpc_result(by_id[call['id']],call['id'],'eth_getLogs'),index) for call in calls]
            except IngestionError as error:
                if error.code!='provider_busy' or attempt==2:raise
                time.sleep(2**attempt if self.http_transport is None else 0)

    def solana(self, method, parameters):
        if method not in {'getVersion', 'getGenesisHash', 'getSlot', 'getBlock', 'getFirstAvailableBlock',
                          'getSignaturesForAddress', 'getTransaction', 'getBalance', 'getAccountInfo', 'getTokenAccountsByOwner',
                          'getMultipleAccounts', 'getEpochInfo', 'getEpochSchedule', 'getInflationReward'}:
            raise ValueError('Only read-only Solana RPC methods are permitted')
        key = self.secrets['api_key']
        if not re.fullmatch(r'[A-Za-z0-9_-]{16,256}', key):
            raise IngestionError('credentials_invalid', 'The Infura key has an invalid format.')
        identifier = len(self.fetches) + 1
        headers = {'Content-Type': 'application/json'}
        if self.secrets.get('api_secret'):
            headers['Authorization'] = 'Basic ' + base64.b64encode((key+':'+self.secrets['api_secret']).encode()).decode()
        value, index = self.request('https://solana-mainnet.infura.io/v3/' + key,
            {'provider': 'infura', 'network': 'solana', 'method': method, 'parameters': parameters},
            headers=headers, content=json.dumps({'jsonrpc': '2.0', 'id': identifier, 'method': method, 'params': parameters}))
        if value.get('id') != identifier or value.get('jsonrpc') != '2.0':
            raise IngestionError('invalid_response', 'Solana RPC response identity does not match the request.')
        if value.get('error'):
            raise IngestionError('solana_rejected', 'The Solana provider rejected this historical read. Its cursor was not advanced.')
        if 'result' not in value:
            raise IngestionError('invalid_response', 'Solana RPC omitted its result.')
        return value['result'], index

    def public(self, service, path, parameters=None, body=None):
        from .public_http import endpoint
        url, method, text = endpoint(service, path, body)
        if any(str(key).lower() in {'key', 'api_key', 'apikey', 'authorization', 'signature'} for key in (parameters or {})):
            raise ValueError('Credential fields cannot be supplied as public query metadata')
        wire_parameters = dict(parameters or {})
        if service.startswith('blockscout:') and self.secrets.get('blockscout_api_key'):
            from .credentials import validate_secret
            key = validate_secret('blockscout_pro', {'api_key': self.secrets['blockscout_api_key']})['api_key']
            network = service.split(':', 1)[1]
            chain = NETWORKS[network]['chain_id']
            gateway_path = '/' + str(chain) + path
            try:
                return self.request('https://api.blockscout.com' + gateway_path,
                    {'provider': 'blockscout_pro', 'index_service': service, 'chain_id': chain,
                     'method': 'GET', 'path': gateway_path, 'parameters': parameters or {}},
                    params=wire_parameters, headers={'Accept': 'application/json', 'Authorization': 'Bearer ' + key},
                    http_method='GET', allow_list=True)
            except IngestionError as error:
                if error.code == 'provider_http' and self.fetches and self.fetches[-1].status in (401, 403):
                    raise IngestionError('blockscout_access', 'Blockscout Pro denied the saved index key. Check its access locally; the history cursor is unchanged.') from None
                raise
        if service == 'blockchair' and self.secrets.get('api_key'):
            from .credentials import validate_secret
            wire_parameters['key'] = validate_secret('blockchair', self.secrets)['api_key']
        return self.request(url, {'provider': service, 'method': method, 'path': path,
                                 'parameters': parameters or {}, **({'body': body} if body is not None else {})},
                            params=wire_parameters, content=json.dumps(body) if body is not None else None,
                            headers={'Content-Type': 'application/json', 'Accept': 'application/json'},
                            http_method=method, allow_list=True, response_text=text)
