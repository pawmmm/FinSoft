"""HyperCore public history; provider retention is an explicit coverage limit."""
import hashlib

from .domain import IngestionError, Page, Record, encode
from .paging import rows_list


class HyperliquidAdapter:
    def __init__(self, repository):
        self.repository = repository

    def prepare(self, source, plan, transport):
        return {**plan, 'prepared': True, 'anchor': {'network': 'hyperliquid-mainnet', 'cutoff_utc': plan['ranges']['fills'][1]}}

    def page(self, source, job, stream, transport, unused=None):
        name, cursor, user = stream['name'], stream['cursor'], source['config']['address']
        if name == 'state':
            position = cursor.get('position', 0)
            query_type = ['clearinghouseState', 'spotClearinghouseState'][position]
            value, index = transport.public('hyperliquid', '/info', body={'type': query_type, 'user': user})
            if not isinstance(value, dict):
                raise IngestionError('invalid_response', 'Hyperliquid returned an invalid account state.')
            return Page([Record('hyperliquid_' + query_type, user + ':' + transport.fetches[index].requested_at, value, index)],
                        {'position': position + 1}, position == 1, 'provider_account_scope_needs_review', False)
        query_type = {'fills': 'userFillsByTime', 'funding': 'userFunding', 'ledger': 'userNonFundingLedgerUpdates',
                      'staking_history': 'delegatorHistory', 'staking_rewards': 'delegatorRewards'}[name]
        last = job['plan']['ranges'][name][1] * 1000
        pending = cursor.get('pending') or [[0, last]]
        low, high = pending[0]
        body = {'type': query_type, 'user': user}
        if name not in ('staking_history', 'staking_rewards'):
            body.update({'startTime': low, 'endTime': high})
        if name == 'fills':
            body['aggregateByTime'] = False
        value, index = transport.public('hyperliquid', '/info', body=body)
        rows_list(value)
        cap = 2000 if name == 'fills' else 500
        if len(value) >= cap:
            if low == high or name in ('staking_history', 'staking_rewards'):
                raise IngestionError('range_limit', 'Hyperliquid history reached a non-pageable timestamp or staking limit. Earlier exports are needed.')
            mid = (low + high)//2
            return Page([], {'pending': [[low, mid], [mid + 1, high]] + pending[1:]})
        records = []
        for row in value:
            stamp = row.get('time')
            if name not in ('staking_history', 'staking_rewards') and (not isinstance(stamp, int) or not low <= stamp <= high):
                raise IngestionError('history_range', 'Hyperliquid ignored the requested history window.')
            identity = str(row.get('tid') or row.get('hash') or hashlib.sha256(encode(row).encode()).hexdigest()) + ':' + str(stamp) + ':' + str((row.get('delta') or {}).get('coin', ''))
            records.append(Record('hyperliquid_' + name, identity, row, index, row.get('hash')))
        return Page(records, {'pending': pending[1:]} if len(pending) > 1 else {}, len(pending) == 1,
                    'provider_retention_needs_review', False)
