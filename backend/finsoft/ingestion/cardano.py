"""Koios mainnet payment/stake discovery and raw history; no tax interpretation."""
import hashlib
import re

from .domain import IngestionError, Page, Record, encode
from .paging import rows_list
from ..cardano_address import stake_address as encoded_stake_address, decode as decode_address

HASH = re.compile(r'[0-9a-f]{64}')


class CardanoAdapter:
    def __init__(self, repository):
        self.repository = repository

    def prepare(self, source, plan, transport):
        value, _ = transport.public('koios', '/tip')
        rows_list(value)
        if len(value) != 1 or not isinstance(value[0].get('block_no'), int):
            raise IngestionError('invalid_response', 'Koios omitted its mainnet chain tip.')
        height = max(0, value[0]['block_no'] - 20)
        for old in plan.get('previous_anchors', []):
            blocks, _ = transport.public('koios', '/blocks', {'block_height': 'eq.' + str(old['through_block'])})
            if not isinstance(blocks, list) or len(blocks) != 1 or blocks[0].get('hash') != old.get('block_hash'):
                raise IngestionError('reorg', 'A saved Cardano block changed. Its history needs review.')
        blocks, _ = transport.public('koios', '/blocks', {'block_height': 'eq.' + str(height)})
        if not isinstance(blocks, list) or len(blocks) != 1 or not isinstance(blocks[0].get('hash'), str):
            raise IngestionError('index_block_missing', 'Koios omitted the requested confirmed block.')
        return {**plan, 'prepared': True, 'ranges': {name: [0, height] for name in plan['ranges']},
                'anchor': {'network': 'cardano-mainnet', 'through_block': height, 'block_hash': blocks[0]['hash'], 'tip_observation': value[0]}}

    def addresses(self, source):
        return sorted({source['config']['address']} | {r['address'] for r in self.repository.latest_values(source['id'], 'cardano_address_reference')})

    def stakes(self, source):
        derived = encoded_stake_address(source['config']['address'])
        return sorted(({derived} if derived else set()) |
                      {r['stake_address'] for r in self.repository.latest_values(source['id'], 'cardano_stake_reference')})

    def page(self, source, job, stream, transport, unused=None):
        if source['config'].get('scope') == 'transactions':
            from .funding_chain_verification import cardano_page
            return cardano_page(source,job,stream,transport,unused or [])
        name, cursor, address = stream['name'], stream['cursor'], source['config']['address']
        if name == 'discovery':
            if not cursor.get('phase'):
                value, index = transport.public('koios', '/address_info', body={'_addresses': [address]})
                rows_list(value)
                records = [Record('cardano_address_reference', address, {'address': address, 'source': 'provided_public_address'}, index)]
                derived = encoded_stake_address(address)
                if derived:
                    records.append(Record('cardano_stake_reference', derived,
                        {'stake_address': derived, 'payment_address': address,
                         'source': 'locally_decoded_cip19_base_address',
                         'scope': 'Encoded stake association; not registration, payment-key or beneficial-ownership proof'}, index))
                for row in value:
                    if row.get('address') != address:
                        raise IngestionError('address_scope', 'Koios returned an unrelated payment address.')
                    records.append(Record('cardano_address_observation', address + ':' + transport.fetches[index].requested_at, row, index))
                    stake = row.get('stake_address')
                    if stake:
                        try:
                            decoded = decode_address(stake)
                            if 'payment_kind' in decoded or derived and stake != derived:
                                raise ValueError('Stake mismatch')
                        except (ValueError, TypeError):
                            raise IngestionError('wrong_network', 'Koios returned an invalid mainnet stake address.')
                        if not derived:
                            records.append(Record('cardano_stake_reference', stake,
                                {'stake_address': stake, 'payment_address': address, 'source': 'index_stake_association'}, index))
                return Page(records, {'phase': 'associated', 'stake_index': 0})
            stakes = self.stakes(source)
            position = cursor.get('stake_index', 0)
            if position >= len(stakes):
                return Page([], cursor, True)
            stake = stakes[position]
            value, index = transport.public('koios', '/account_addresses', body={'_stake_addresses': [stake], '_first_only': False, '_empty': True})
            rows_list(value)
            records = []
            for row in value:
                if row.get('stake_address', stake) != stake:
                    raise IngestionError('address_scope', 'Koios returned an unrelated stake account.')
                addresses = row.get('addresses')
                if addresses is None and isinstance(row.get('address'), str):
                    addresses = [row['address']]
                if not isinstance(addresses, list):
                    raise IngestionError('invalid_response', 'Koios omitted associated payment addresses.')
                for candidate in addresses:
                    payment = candidate.get('address') if isinstance(candidate, dict) else candidate
                    try:
                        decoded = decode_address(payment)
                        if 'payment_kind' not in decoded or decoded.get('stake_address', stake) != stake:
                            raise ValueError('Stake mismatch')
                    except (ValueError, TypeError):
                        raise IngestionError('wrong_network', 'Koios returned an invalid mainnet payment address.')
                    records.append(Record('cardano_address_reference', payment, {'address': payment, 'stake_address': stake, 'source': 'index_stake_association'}, index))
            return Page(records, {'phase': 'associated', 'stake_index': position + 1}, position + 1 >= len(stakes))
        if name == 'transactions':
            addresses = self.addresses(source)
            position = cursor.get('address_index', 0)
            if position >= len(addresses):
                return Page([], cursor, True)
            target, offset = addresses[position], cursor.get('offset', 0)
            value, index = transport.public('koios', '/address_txs',
                {'limit': 1000, 'offset': offset, 'order': 'block_height.asc,tx_hash.asc', 'block_height': 'lte.' + str(job['plan']['anchor']['through_block'])},
                body={'_addresses': [target], '_after_block_height': 0})
            rows_list(value)
            records = []
            for row in value:
                if not HASH.fullmatch(str(row.get('tx_hash', ''))) or not isinstance(row.get('block_height'), int) or row['block_height'] > job['plan']['anchor']['through_block']:
                    raise IngestionError('transaction_range', 'Koios returned a transaction outside the pinned address range.')
                records.append(Record('cardano_tx_reference', row['tx_hash'], {**row, 'address': target}, index, row['tx_hash'], row['block_height']))
            fingerprint = hashlib.sha256(encode(value).encode()).hexdigest()
            if value and offset and fingerprint == cursor.get('signature'):
                raise IngestionError('pagination_stalled', 'Koios repeated a transaction page.')
            return Page(records, {'address_index': position, 'offset': offset + len(value), 'signature': fingerprint} if value else {'address_index': position + 1},
                        not value and position + 1 >= len(addresses))
        if name == 'details':
            pending = [r['tx_hash'] for r in self.repository.pending_values(source['id'], 'cardano_tx_reference', 'cardano_transaction', 10)]
            if not pending:
                return Page([], {}, True)
            value, index = transport.public('koios', '/tx_info', body={'_tx_hashes': pending, '_inputs': True, '_metadata': True, '_assets': True, '_withdrawals': True, '_certs': True, '_scripts': True})
            rows_list(value)
            if {r.get('tx_hash') for r in value} != set(pending):
                raise IngestionError('transaction_missing', 'Koios omitted one or more historical transactions.')
            return Page([Record('cardano_transaction', r['tx_hash'], r, index, r['tx_hash'], r.get('block_height')) for r in value], {})
        stakes = self.stakes(source)
        if name == 'rewards':
            position = cursor.get('stake_index', 0)
            if position >= len(stakes):
                return Page([], cursor, True)
            value, index = transport.public('koios', '/account_rewards', body={'_stake_addresses': [stakes[position]]})
            rows_list(value)
            if len(value) >= 1000:
                raise IngestionError('range_limit', 'Cardano reward history reached the provider row cap.')
            return Page([Record('cardano_rewards', stakes[position] + ':' + transport.fetches[index].requested_at, {'stake_address': stakes[position], 'rows': value}, index)],
                        {'stake_index': position + 1}, position + 1 >= len(stakes))
        addresses, offset = self.addresses(source), cursor.get('offset', 0)
        batch = addresses[offset:offset + 20]
        if not batch:
            return Page([], cursor, True, 'provided_stake_scope_needs_reconciliation', False)
        value, index = transport.public('koios', '/address_info', body={'_addresses': batch})
        rows_list(value)
        if any(r.get('address') not in batch for r in value):
            raise IngestionError('address_scope', 'Koios returned an unrelated balance observation.')
        if offset + len(batch) >= len(addresses):
            blocks, _ = transport.public('koios', '/blocks', {'block_height': 'eq.' + str(job['plan']['anchor']['through_block'])})
            if not isinstance(blocks, list) or len(blocks) != 1 or blocks[0].get('hash') != job['plan']['anchor']['block_hash']:
                raise IngestionError('reorg', 'The pinned Cardano block changed. Its history needs review.')
        return Page([Record('cardano_address_observation', r['address'] + ':' + transport.fetches[index].requested_at, r, index) for r in value],
                    {'offset': offset + len(batch)}, offset + len(batch) >= len(addresses), 'provided_stake_scope_needs_reconciliation', False)
