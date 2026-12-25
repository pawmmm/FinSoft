"""Pinned, paginated archival Algorand reads through Nodely's public indexer."""
import base64
import hashlib
import re

from .domain import IngestionError, Page, Record, encode

GENESIS_HASH = 'wGHE2Pwdvd7S12BL5FaOP20EGYesN73ktiC1qzkkit8='
GENESIS_ID = 'mainnet-v1.0'
TX_ID = re.compile(r'[A-Z2-7]{52}')


def header(value, expected):
    if (not isinstance(value, dict) or type(value.get('round')) is not int or value['round'] != expected
            or value.get('genesis-id') != GENESIS_ID or value.get('genesis-hash') != GENESIS_HASH):
        raise IngestionError('wrong_network', 'The Algorand block does not match the requested mainnet and round.')
    return value


def previous_hash(value):
    text = value.get('previous-block-hash')
    try:
        if not isinstance(text, str) or len(base64.b64decode(text, validate=True)) != 32:
            raise ValueError
    except ValueError:
        raise IngestionError('invalid_response', 'The Algorand header omitted a valid preceding block hash.') from None
    return text


def touches(value, address):
    # Account-list inclusion can be through an inner call or an explicit app
    # account, not only the outer payment's sender and recipient.
    if isinstance(value, dict):
        return any(key not in ('note', 'logs', 'signature') and touches(child, address) for key, child in value.items())
    if isinstance(value, list):
        return any(touches(child, address) for child in value)
    return value == address


class AlgorandAdapter:
    def __init__(self, repository):
        self.repository = repository

    def check_anchor(self, anchor, transport):
        following, _ = transport.public('algorand', '/v2/blocks/' + str(anchor['block_number'] + 1), {'header-only': 'true'})
        if previous_hash(header(following, anchor['block_number'] + 1)) != anchor['block_hash']:
            raise IngestionError('reorg', 'The pinned Algorand block changed. Cancel this job and review a new history range.')

    def prepare(self, source, plan, transport):
        health, _ = transport.public('algorand', '/health')
        if (not isinstance(health, dict) or health.get('db-available') is not True
                or health.get('is-migrating') is not False or type(health.get('round')) is not int or health['round'] < 1):
            raise IngestionError('indexing_pending', 'The Algorand indexer is not ready to serve a stable round.')
        genesis, _ = transport.public('algorand', '/v2/blocks/0', {'header-only': 'true'})
        header(genesis, 0)
        for old in plan.get('previous_anchors', []):
            self.check_anchor(old, transport)
        cutoff = health['round'] - 1
        following, _ = transport.public('algorand', '/v2/blocks/' + str(cutoff + 1), {'header-only': 'true'})
        anchor = {'network': 'algorand', 'chain_id': GENESIS_ID, 'genesis_hash': GENESIS_HASH,
                  'block_number': cutoff, 'block_hash': previous_hash(header(following, cutoff + 1)),
                  'provider': 'Nodely archival mainnet indexer'}
        start = plan['ranges']['transactions'][0]
        if start > cutoff:
            raise IngestionError('range_future', 'The requested Algorand history starts after the indexed cutoff.')
        return {**plan, 'prepared': True, 'anchor': anchor,
                'ranges': {'transactions': [start, cutoff], 'state': [None, None]}}

    def page(self, source, job, stream, transport, unused=None):
        address, cursor = source['config']['address'], stream['cursor']
        anchor = job['plan']['anchor']; start, end = job['plan']['ranges'][stream['name']]
        state_tail = stream['name'] == 'state'
        if state_tail and cursor.get('phase') != 'tail':
            # The free archival service supports historical transactions but
            # not rewinding account state. Freeze its current observation and
            # prove the intervening transaction tail in subsequent pages.
            result, fetch = transport.public('algorand', '/v2/accounts/' + address,
                                              {'include-all': 'true'})
            account = result.get('account') if isinstance(result, dict) else None
            if (not isinstance(account, dict) or account.get('address') != address
                    or type(account.get('round')) is not int or account['round'] < anchor['block_number']
                    or type(result.get('current-round')) is not int or result['current-round'] < account['round']
                    or any(type(account.get(key)) is not int or account[key] < 0 for key in
                           ('amount', 'amount-without-pending-rewards', 'pending-rewards'))):
                raise IngestionError('state_round_mismatch', 'The indexer did not identify exact account amounts and their observation round.')
            observed_round = account['round']
            state_header, _ = transport.public('algorand', '/v2/blocks/' + str(observed_round), {'header-only': 'true'})
            state_fingerprint = hashlib.sha256(encode(header(state_header, observed_round)).encode()).hexdigest()
            state_anchor = {'network': 'algorand', 'block_number': observed_round, 'header_sha256': state_fingerprint,
                            'genesis_hash': GENESIS_HASH}
            return Page([Record('algorand_account', address + ':' + str(observed_round),
                {'address': address, 'network': 'algorand', 'account': account, 'anchor': state_anchor,
                 'history_anchor': anchor, 'observation_scope': 'current_account_requires_verified_transaction_tail'}, fetch, block_number=observed_round)],
                {'phase': 'tail', 'min_round': anchor['block_number'] + 1, 'max_round': observed_round,
                 'state_header_sha256': state_fingerprint})
        if state_tail:
            start, end = cursor['min_round'], cursor['max_round']
        parameters = {'min-round': start, 'max-round': end, 'limit': 1000}
        if cursor.get('next'):
            parameters['next'] = cursor['next']
        if start <= end:
            result, fetch = transport.public('algorand', '/v2/accounts/' + address + '/transactions', parameters)
        else:
            # An observation at the original cutoff has an empty interval;
            # obtain a real header fetch below for the tail-proof record.
            result, fetch = {'transactions': [], 'current-round': end}, None
        rows = result.get('transactions') if isinstance(result, dict) else None
        if not isinstance(rows, list) or len(rows) > 1000 or type(result.get('current-round')) is not int or result['current-round'] < end:
            raise IngestionError('pagination_shape', 'The Algorand indexer omitted the expected transaction page and indexed round.')
        records, ids = [], []
        for value in rows:
            tx = value.get('id') if isinstance(value, dict) else None
            if (not isinstance(tx, str) or not TX_ID.fullmatch(tx) or tx in ids
                    or type(value.get('confirmed-round')) is not int or not start <= value['confirmed-round'] <= end
                    or type(value.get('round-time')) is not int or not touches(value, address)
                    or value.get('genesis-id', GENESIS_ID) != GENESIS_ID
                    or value.get('genesis-hash', GENESIS_HASH) != GENESIS_HASH):
                raise IngestionError('record_identity', 'An Algorand transaction did not confirm its mainnet identity, round or address scope.')
            ids.append(tx)
            records.append(Record('algorand_transaction', tx, value, fetch, tx, value['confirmed-round']))
        next_token = result.get('next-token')
        if self.repository.job_has_identities(job['id'], 'algorand_transaction', ids):
            raise IngestionError('pagination_stalled', 'The Algorand indexer repeated a transaction under another page cursor.')
        signature = hashlib.sha256(encode(rows).encode()).hexdigest()
        if next_token is not None and (not rows or not isinstance(next_token, str)
                or not re.fullmatch(r'[A-Za-z0-9+/_=-]{1,256}', next_token)
                or next_token == cursor.get('next') or next_token in cursor.get('seen', [])):
            raise IngestionError('pagination_stalled', 'The Algorand indexer did not advance its page cursor.')
        if rows and signature in cursor.get('page_signatures', []):
            raise IngestionError('pagination_stalled', 'The Algorand indexer repeated a transaction page.')
        if not next_token:
            self.check_anchor(anchor, transport)
            if state_tail:
                state_header, proof_fetch = transport.public('algorand', '/v2/blocks/' + str(end), {'header-only': 'true'})
                current_fingerprint = hashlib.sha256(encode(header(state_header, end)).encode()).hexdigest()
                if current_fingerprint != cursor['state_header_sha256']:
                    raise IngestionError('reorg', 'The block of the Algorand balance observation changed.')
                records.append(Record('algorand_state_tail', address + ':' + str(end),
                    {'address': address, 'network': 'algorand', 'min_round': start, 'max_round': end,
                     'state_header_sha256': current_fingerprint, 'status': 'verified_pagination_complete',
                     'transaction_ids': cursor.get('transaction_ids', []) + ids}, proof_fetch, block_number=end))
        following = {**cursor, 'next': next_token, 'seen': cursor.get('seen', []) + ([next_token] if next_token else []),
                     'page_signatures': cursor.get('page_signatures', []) + [signature]}
        if state_tail:
            following['transaction_ids'] = cursor.get('transaction_ids', []) + ids
        return Page(records, following, not next_token,
                    'current_account_with_verified_transaction_tail' if state_tail else 'fetched_provider_range', not state_tail)
