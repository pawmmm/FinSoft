"""Crypto APIs indexed UTXO history, pinned cutoffs and explicit sync holds."""
import hashlib
import json
import re

from .domain import IngestionError, Page, Record, encode
from .watch_only import derived_address

CHAINS = {'litecoin': 'litecoin', 'bitcoin_cash': 'bitcoin-cash', 'dash': 'dash', 'zcash': 'zcash'}
HASH = re.compile(r'[0-9a-f]{64}')


def canonical(address, network):
    if not isinstance(address, str):
        return None
    return address.removeprefix('bitcoincash:').lower() if network == 'bitcoin_cash' else address


def item(data):
    if not isinstance(data.get('item'), dict):
        raise IngestionError('invalid_response', 'Crypto APIs omitted the requested data item.')
    return data['item']


def block_item(data, expected_height=None):
    value = item(data)
    height = value.get('height')
    if (type(height) is not int or height < 0 or not HASH.fullmatch(str(value.get('hash', '')))
            or expected_height is not None and height != expected_height):
        raise IngestionError('invalid_response', 'Crypto APIs returned an invalid block identity.')
    return value


def list_page(data, cursor):
    rows = data.get('items')
    if not isinstance(rows, list) or len(rows) > 50 or any(not isinstance(row, dict) for row in rows) or type(data.get('hasMore')) is not bool:
        raise IngestionError('pagination_shape', 'Crypto APIs omitted its explicit page-completion marker.')
    following = data.get('nextStartingAfter') if data['hasMore'] else None
    if data['hasMore'] and (not rows or not isinstance(following, str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', following)
            or following == cursor.get('next') or following in cursor.get('seen', [])):
        raise IngestionError('pagination_stalled', 'Crypto APIs did not advance its history cursor.')
    return rows, following


class CryptoApisAdapter:
    def __init__(self, repository):
        self.repository = repository

    @staticmethod
    def paths(source):
        chain = CHAINS[source['config']['network']]
        address = source['config'].get('address') or derived_address(source['config'], 0, 0)
        return (f'/addresses-historical/manage/{chain}/mainnet',
                f'/addresses-historical/utxo/{chain}/mainnet/{address}',
                f'/blocks/utxo/{chain}/mainnet')

    def prepare(self, source, plan, transport):
        _, _, blocks = self.paths(source)
        head, _ = transport.cryptoapis(blocks + '/latest/details')
        height = max(0, block_item(head)['height'] - source['config']['confirmation_lag'])
        confirmed, _ = transport.cryptoapis(blocks + '/height/' + str(height) + '/details')
        pinned = block_item(confirmed, height)
        anchor = {'network': source['config']['network'], 'block_number': height,
                  'block_hash': pinned['hash'], 'confirmation_lag': source['config']['confirmation_lag']}
        streams = ('addresses',) if source['config'].get('xpub') else ('indexing', 'transactions', 'state')
        return {**plan, 'prepared': True, 'anchor': anchor,
                'ranges': {name: [0, height] for name in streams}}

    def check_anchor(self, source, plan, transport):
        _, _, blocks = self.paths(source)
        anchor = plan['anchor']
        value, _ = transport.cryptoapis(blocks + '/height/' + str(anchor['block_number']) + '/details')
        if block_item(value, anchor['block_number'])['hash'] != anchor['block_hash']:
            raise IngestionError('reorg', 'The pinned Crypto APIs block changed. Cancel this job and review a new backfill.')

    def page(self, source, job, stream, transport, unused=None):
        if source['config'].get('xpub'):
            from .cryptoapis_hd import address_page
            return address_page(self, source, job, stream, transport)
        if stream['name'] == 'indexing':
            return self.index_page(source, stream, transport)
        if stream['name'] == 'transactions':
            return self.transactions_page(source, job, stream, transport)
        return self.state_page(source, job, stream, transport)

    def index_page(self, source, stream, transport):
        manage, _, _ = self.paths(source)
        config, cursor = source['config'], stream['cursor']
        parameters = {'limit': 50}
        if cursor.get('next'):
            parameters['startingAfter'] = cursor['next']
        data, fetch = transport.cryptoapis(manage, parameters)
        rows, following = list_page(data, cursor)
        address = canonical(config['address'], config['network'])
        for row in rows:
            if canonical(row.get('address'), config['network']) != address:
                continue
            if row.get('blockchain') != CHAINS[config['network']] or row.get('network') != 'mainnet':
                raise IngestionError('address_scope', 'Crypto APIs returned the address under a different chain or network.')
            if row.get('isActive') is not True:
                raise IngestionError('cryptoapis_inactive', 'This Crypto APIs address index is inactive. Review it in the provider dashboard before resuming.')
            if row.get('syncStatus') not in ('completed', 'synced'):
                raise IngestionError('indexing_pending', 'Crypto APIs is still indexing this address. Resume after its sync completes; no empty history was accepted.')
            record = Record('cryptoapis_address_index', config['address'],
                            {'network': config['network'], 'index': row}, fetch)
            return Page([record], cursor, True, checkpoint=False)
        if following:
            return Page([], {**cursor, 'next': following, 'seen': cursor.get('seen', []) + [following]})
        if cursor.get('registered'):
            raise IngestionError('indexing_pending', 'Crypto APIs has not exposed the newly registered index yet. Resume after its sync completes.')
        data, registered = transport.cryptoapis(manage, index_address=config['address'])
        value = data.get('item')
        if value is not None and (not isinstance(value, dict)
                or canonical(value.get('address'), config['network']) != address):
            raise IngestionError('address_scope', 'Crypto APIs did not confirm the requested index address.')
        record = Record('cryptoapis_index_registration', config['address'] + ':' + transport.fetches[registered].requested_at,
                        {'address': config['address'], 'network': config['network'], 'provider_response': data}, registered)
        return Page([record], {'registered': True})

    def transactions_page(self, source, job, stream, transport, *, address_scope=False):
        config, cursor = source['config'], stream['cursor']
        _, history, _ = self.paths(source)
        parameters = {'limit': config['page_size'], 'sortingOrder': 'ascending'}
        if cursor.get('next'):
            parameters['startingAfter'] = cursor['next']
        data, fetch = transport.cryptoapis(history + '/transactions', parameters)
        rows, following = list_page(data, cursor)
        records, identities = [], []
        height = cursor.get('last_height', -1)
        cutoff = job['plan']['anchor']['block_number']
        beyond_cutoff = False
        for row in rows:
            tx = row.get('hash')
            block = row.get('minedInBlock')
            if (not isinstance(tx, str) or not HASH.fullmatch(tx) or tx in identities
                    or not isinstance(block, dict) or type(block.get('height')) is not int
                    or block['height'] < 0 or not HASH.fullmatch(str(block.get('hash', '')))):
                raise IngestionError('record_identity', 'Crypto APIs returned an invalid or repeated confirmed transaction.')
            if block['height'] < height:
                raise IngestionError('pagination_order', 'Crypto APIs history is not in ascending block order. The cursor was not advanced.')
            height = block['height']
            identities.append(tx)
            inputs, outputs = row.get('inputs'), row.get('outputs')
            if not isinstance(inputs, list) or not isinstance(outputs, list) or not outputs:
                raise IngestionError('transaction_incomplete', 'Crypto APIs omitted transaction inputs or outputs.')
            if any(not isinstance(entry, dict) or not isinstance(entry.get('addresses', []), list)
                   or any(not isinstance(address, str) for address in entry.get('addresses', []))
                   for entry in inputs + outputs):
                raise IngestionError('transaction_incomplete', 'Crypto APIs returned invalid transaction address fields.')
            addresses = [canonical(address, config['network']) for entry in inputs + outputs for address in entry.get('addresses', [])]
            if canonical(config['address'], config['network']) not in addresses:
                raise IngestionError('address_scope', 'A Crypto APIs transaction could not be tied to the requested address.')
            if height > cutoff:
                beyond_cutoff = True
                continue
            records.append(Record('utxo_transaction', tx, row, fetch, tx, height))
            if address_scope:
                records.append(Record('utxo_transaction_address', config['address'] + ':' + tx,
                                      {'address': config['address'], 'network': config['network'], 'txid': tx}, fetch, tx, height))
        signature = hashlib.sha256(encode(identities).encode()).hexdigest() if identities else None
        if signature and signature in cursor.get('seen_pages', []):
            raise IngestionError('pagination_stalled', 'Crypto APIs repeated a transaction page under another cursor.')
        family = 'utxo_transaction_address' if address_scope else 'utxo_transaction'
        scoped_ids = [config['address'] + ':' + tx for tx in identities] if address_scope else identities
        if self.repository.job_has_identities(job['id'], family, scoped_ids):
            raise IngestionError('pagination_stalled', 'Crypto APIs repeated a transaction already fetched by this job.')
        done = following is None or beyond_cutoff
        following_cursor = {'next': following, 'last_height': height,
                            'seen': cursor.get('seen', []) + ([following] if following else []),
                            'seen_pages': cursor.get('seen_pages', []) + ([signature] if signature else [])}
        if done:
            self.check_anchor(source, job['plan'], transport)
        empty_unverified = done and not identities and not cursor.get('seen_pages')
        return Page(records, following_cursor, done,
                    'empty_provider_history_needs_validation' if empty_unverified else 'fetched_provider_range',
                    not empty_unverified)

    def state_page(self, source, job, stream, transport):
        config = source['config']
        _, history, blocks = self.paths(source)
        prefix = {'address': config['address'], 'network': config['network']}
        if stream['cursor'].get('phase') != 'statistics':
            latest, head_fetch = transport.cryptoapis(blocks + '/latest/details')
            head = block_item(latest)
            balance_path = history.replace('/addresses-historical/', '/addresses-latest/') + '/balance'
            balance, balance_fetch = transport.cryptoapis(balance_path)
            confirmed = item(balance).get('confirmedBalance')
            if not isinstance(confirmed, dict) or not isinstance(confirmed.get('amount'), str):
                raise IngestionError('invalid_response', 'Crypto APIs omitted the exact confirmed balance.')
            self.check_anchor(source, job['plan'], transport)
            stamp = transport.fetches[balance_fetch].requested_at
            records = [Record('utxo_balance', config['address'] + ':' + stamp,
                       {**prefix, 'balance': item(balance), 'observation_scope': 'current_confirmed_provider_balance_not_pinned_cutoff_balance'}, balance_fetch),
                       Record('cryptoapis_state_head', str(head['height']) + ':' + head['hash'], head, head_fetch)]
            return Page(records, {'phase': 'statistics'})
        try:
            statistics, stats_fetch = transport.cryptoapis(history + '/statistics')
        except IngestionError as error:
            if not transport.fetches:
                raise
            last = transport.fetches[-1]
            try:
                provider_error = json.loads(last.body).get('error', {})
            except (ValueError, UnicodeError):
                provider_error = {}
            unsupported = (error.code == 'provider_http' and last.status == 409
                           and isinstance(provider_error, dict) and provider_error.get('code') == 'invalid_data'
                           and any(isinstance(detail, dict) and detail.get('attribute') == 'blockchain'
                                   for detail in provider_error.get('details', [])))
            unavailable = error.code == 'provider_busy' and 500 <= last.status <= 599
            if not unsupported and not unavailable:
                raise
            record = Record('coverage_gap', 'statistics:' + last.requested_at,
                            {**prefix, 'reason': 'provider_statistics_unavailable', 'http_status': last.status,
                             'history_count_validation': 'unresolved', 'balance_observation': 'saved_separately'},
                            len(transport.fetches) - 1)
            return Page([record], stream['cursor'], True, 'provided_address_scope_statistics_unavailable', False)
        stats = item(statistics)
        if canonical(stats.get('address'), config['network']) != canonical(config['address'], config['network']):
            raise IngestionError('address_scope', 'Crypto APIs statistics did not identify the requested address.')
        counts = stats.get('transactionCounts')
        if (type(stats.get('blockHeight')) is not int or not isinstance(counts, dict)
                or any(type(counts.get(name)) is not int or counts[name] < 0 for name in ('incoming', 'outgoing'))):
            raise IngestionError('invalid_response', 'Crypto APIs omitted its indexed transaction counts or observation block.')
        if stats['blockHeight'] < job['plan']['anchor']['block_number']:
            raise IngestionError('indexing_pending', 'The Crypto APIs address index is behind the pinned cutoff. Resume when indexing catches up.')
        self.check_anchor(source, job['plan'], transport)
        records = [Record('utxo_address', config['address'] + ':' + str(stats['blockHeight']), {**prefix, 'statistics': stats}, stats_fetch)]
        return Page(records, stream['cursor'], True, 'provided_address_scope_only', False)
