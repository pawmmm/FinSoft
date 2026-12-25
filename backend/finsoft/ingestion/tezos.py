"""TzKT operation and FA1.2/FA2 transfer paging on a pinned mainnet head."""
from .domain import IngestionError, Page, Record
from .paging import rows_list


class TezosAdapter:
    def prepare(self, source, plan, transport):
        head, _ = transport.public('tzkt', '/head')
        if not isinstance(head, dict) or head.get('chainId') != 'NetXdQprcVkpaWU' or not isinstance(head.get('level'), int):
            raise IngestionError('wrong_network', 'TzKT did not confirm the Tezos mainnet head.')
        if head.get('synced') is False:
            raise IngestionError('index_behind', 'The Tezos index is not synchronized.')
        for old in plan.get('previous_anchors', []):
            block, _ = transport.public('tzkt', '/blocks/' + str(old['level']))
            if block.get('hash') != old.get('block_hash'):
                raise IngestionError('reorg', 'A saved Tezos block changed. Its history needs review.')
        level = max(0, head['level'] - 2)
        block, _ = transport.public('tzkt', '/blocks/' + str(level))
        if block.get('level') != level or not isinstance(block.get('hash'), str):
            raise IngestionError('index_block_missing', 'TzKT omitted the requested confirmed block.')
        return {**plan, 'prepared': True, 'ranges': {s: [0, level] for s in plan['ranges']},
                'anchor': {'level': level, 'block_hash': block['hash'], 'index': 'tzkt-mainnet', 'confirmation_lag': 2}}

    def page(self, source, job, stream, transport, unused=None):
        name, cursor, address = stream['name'], stream['cursor'], source['config']['address']
        if name == 'state':
            value, index = transport.public('tzkt', '/accounts/' + address)
            block, _ = transport.public('tzkt', '/blocks/' + str(job['plan']['anchor']['level']))
            if block.get('hash') != job['plan']['anchor']['block_hash']:
                raise IngestionError('reorg', 'The pinned Tezos block changed. Its history needs review.')
            return Page([Record('tezos_account_observation', address + ':' + transport.fetches[index].requested_at, value, index)], {}, True)
        params = {'limit': 1000, 'sort.asc': 'id', 'level.le': job['plan']['anchor']['level']}
        if name == 'operations':
            path = '/accounts/' + address + '/operations'
            # The account aggregate endpoint walks newest-to-oldest by lastId;
            # token transfers below use the documented ascending id filter.
            params = {'limit': 1000}
            if cursor.get('last_id') is not None:
                params['lastId'] = cursor['last_id']
        else:
            path = '/tokens/transfers'
            params['anyof.from.to'] = address
            if cursor.get('last_id') is not None:
                params['id.gt'] = cursor['last_id']
        values, index = transport.public('tzkt', path, params)
        rows_list(values)
        ids = [r.get('id') for r in values]
        descending = name == 'operations'
        if any(not isinstance(x, int) for x in ids) or (ids and (
            ids != sorted(ids, reverse=descending) or
            (cursor.get('last_id') is not None and (max(ids) >= cursor['last_id'] if descending else min(ids) <= cursor['last_id'])))):
            raise IngestionError('pagination_stalled', 'TzKT did not advance the requested operation/transfer IDs.')
        family = 'tezos_operation' if name == 'operations' else 'tezos_token_transfer'
        def account(value):
            return value.get('address') if isinstance(value, dict) else value
        if name == 'token_transfers' and any(address not in (account(r.get('from')), account(r.get('to'))) for r in values):
            raise IngestionError('address_scope', 'TzKT returned token transfers outside the requested address.')
        return Page([Record(family, str(r['id']), r, index, r.get('hash'), r.get('level')) for r in values if isinstance(r.get('level'), int) and r['level'] <= job['plan']['anchor']['level']],
                    {'last_id': min(ids) if descending else max(ids)} if ids else cursor, not values)
