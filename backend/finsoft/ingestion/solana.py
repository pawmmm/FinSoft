"""Finalized Solana history with iterative token-account discovery."""
import re

from .domain import IngestionError, Page, Record
from .paging import rows_list, paging_guard

MAINNET_GENESIS = '5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d'
TOKEN_PROGRAMS = ['TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA',
                  'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb']
ADDRESS = re.compile(r'[1-9A-HJ-NP-Za-km-z]{32,44}')
SIGNATURE = re.compile(r'[1-9A-HJ-NP-Za-km-z]{64,90}')


def token_account_references(value, owner, signature, fetch_index):
    """Discover the same historical accounts from fetched or retained reads.

    A retained transaction must not bypass closed-account discovery merely
    because a normal backfill no longer needs to fetch its signature again.
    """
    message = value['transaction'].get('message', {})
    keys = [key.get('pubkey') if isinstance(key, dict) else key for key in message.get('accountKeys', [])]
    meta = value.get('meta') or {}
    accounts = set()
    for balance in (meta.get('preTokenBalances') or []) + (meta.get('postTokenBalances') or []):
        position = balance.get('accountIndex')
        if balance.get('owner') == owner:
            if type(position) is not int or not 0 <= position < len(keys):
                raise IngestionError('account_scope', 'A historical token account has no valid native account position.')
            accounts.add(keys[position])
    entries = list(message.get('instructions') or [])
    for group in meta.get('innerInstructions') or []:
        entries.extend(group.get('instructions') or [])
    for entry in entries:
        if entry.get('programId') not in TOKEN_PROGRAMS:
            continue
        parsed = entry.get('parsed') or {}; info = parsed.get('info') or {}
        if parsed.get('type') in {'initializeAccount', 'initializeAccount2', 'initializeAccount3', 'closeAccount'} and info.get('owner') == owner:
            accounts.add(info.get('account'))
    if any(not isinstance(account, str) or not ADDRESS.fullmatch(account) for account in accounts):
        raise IngestionError('account_scope', 'Solana returned an invalid historical token account.')
    return [Record('solana_token_account', account,
                   {'address': account, 'owner': owner, 'discovered_in': signature}, fetch_index)
            for account in sorted(accounts)]


class SolanaAdapter:
    def __init__(self, repository):
        self.repository = repository

    def prepare(self, source, plan, transport):
        genesis, _ = transport.solana('getGenesisHash', [])
        if genesis != MAINNET_GENESIS:
            raise IngestionError('wrong_network', 'The Solana endpoint is not mainnet.')
        for old in plan.get('previous_anchors', []):
            block, _ = transport.solana('getBlock', [old['slot'], {'transactionDetails': 'none', 'rewards': False, 'commitment': 'finalized', 'maxSupportedTransactionVersion': 0}])
            if not isinstance(block, dict) or block.get('blockhash') != old['block_hash']:
                raise IngestionError('reorg', 'A saved Solana block changed. Its history needs review.')
        slot, _ = transport.solana('getSlot', [{'commitment': 'finalized'}])
        if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0:
            raise IngestionError('invalid_response', 'Solana returned an invalid finalized slot.')
        block, _ = transport.solana('getBlock', [slot, {'transactionDetails': 'none', 'rewards': False, 'commitment': 'finalized', 'maxSupportedTransactionVersion': 0}])
        if not isinstance(block, dict) or not isinstance(block.get('blockhash'), str):
            raise IngestionError('finality_unavailable', 'The finalized Solana block is unavailable.')
        return {**plan, 'prepared': True, 'ranges': {name: [0, slot] for name in plan['ranges']},
                'anchor': {'genesis_hash': genesis, 'slot': slot, 'block_hash': block['blockhash']}}

    def targets(self, source):
        return sorted({source['config']['address']} | {r['address'] for r in self.repository.latest_values(source['id'], 'solana_token_account')})

    def signature_page(self, source, job, cursor, transport, target):
        options = {'limit': 1000, 'commitment': 'finalized'}
        if cursor.get('next'):
            options['before'] = cursor['next']
        rows, index = transport.solana('getSignaturesForAddress', [target, options])
        rows_list(rows)
        if any(not isinstance(r.get('slot'), int) or not SIGNATURE.fullmatch(str(r.get('signature', ''))) for r in rows):
            raise IngestionError('invalid_response', 'Solana omitted a transaction slot or signature.')
        following = rows[-1]['signature'] if rows else None
        guard = paging_guard(cursor, rows, following)
        limit = job['plan']['anchor']['slot']
        records = [Record('solana_signature', r['signature'], {**r, 'history_address': target}, index,
                          r['signature'], r['slot']) for r in rows if r['slot'] <= limit]
        if not rows:
            records.append(Record('solana_scanned_address', target + ':' + str(limit), {'address': target, 'through_slot': limit}, index))
        return records, guard, not rows

    def page(self, source, job, stream, transport, unused=None):
        if source['config'].get('scope') == 'transactions':
            from .funding_chain_verification import solana_page
            return solana_page(source,job,stream,transport,unused or [])
        name, cursor = stream['name'], stream['cursor']
        address, anchor = source['config']['address'], job['plan']['anchor']
        if name == 'discovery':
            position = cursor.get('program', 0)
            result, index = transport.solana('getTokenAccountsByOwner', [address, {'programId': TOKEN_PROGRAMS[position]}, {'encoding': 'jsonParsed', 'commitment': 'finalized'}])
            if not isinstance(result, dict):
                raise IngestionError('invalid_response', 'Solana returned invalid token-account discovery.')
            rows = rows_list(result.get('value'))
            records = []
            for row in rows:
                info = row.get('account', {}).get('data', {}).get('parsed', {}).get('info', {})
                if not ADDRESS.fullmatch(str(row.get('pubkey', ''))) or info.get('owner') != address:
                    raise IngestionError('account_scope', 'A token account does not belong to the requested public owner.')
                records.append(Record('solana_token_account', row['pubkey'], {'address': row['pubkey'], 'owner': address, 'program': TOKEN_PROGRAMS[position], 'raw': row}, index))
            records.append(Record('solana_token_account_observation', TOKEN_PROGRAMS[position] + ':' + str(result.get('context', {}).get('slot')), result, index))
            return Page(records, {'program': position + 1}, position + 1 == len(TOKEN_PROGRAMS))
        if name == 'signatures':
            targets = self.targets(source)
            target = next((x for x in targets if x >= cursor.get('address', '')), None)
            if target is None:
                return Page([], cursor, True)
            records, guard, done = self.signature_page(source, job, cursor, transport, target)
            if not done:
                return Page(records, {**guard, 'address': target})
            remaining = [x for x in targets if x > target]
            return Page(records, {'address': remaining[0]} if remaining else {}, not remaining)
        if name == 'transactions':
            pending = self.repository.pending_values(source['id'], 'solana_signature', 'solana_transaction', 1)
            target = pending[0] if pending else None
            if target:
                signature = target['signature']
                result, index = transport.solana('getTransaction', [signature, {'encoding': 'jsonParsed', 'commitment': 'finalized', 'maxSupportedTransactionVersion': 0}])
                if not isinstance(result, dict) or result.get('transaction', {}).get('signatures', [None])[0] != signature:
                    raise IngestionError('transaction_missing', 'A historical Solana transaction is unavailable. Coverage is incomplete.')
                if result.get('slot') != target['slot'] or result['slot'] > anchor['slot']:
                    raise IngestionError('transaction_range', 'A Solana transaction does not match its pinned history reference.')
                records = [Record('solana_transaction', signature, result, index, signature, result['slot'])]
                records.extend(token_account_references(result, address, signature, index))
                return Page(records, cursor)
            # Newly discovered historical token accounts get their own complete
            # signature walks. Repeat to a fixed point before finishing.
            scanned = {r['address'] for r in self.repository.latest_values(source['id'], 'solana_scanned_address') if r['through_slot'] >= anchor['slot']}
            target_address = cursor.get('discovered_address') or next((a for a in self.targets(source) if a not in scanned), None)
            if target_address:
                records, guard, done = self.signature_page(source, job, cursor, transport, target_address)
                return Page(records, {} if done else {**guard, 'discovered_address': target_address})
            return Page([], {}, True)
        result, index = transport.solana('getBalance', [address, {'commitment': 'finalized', 'minContextSlot': anchor['slot']}])
        if not isinstance(result, dict) or not isinstance(result.get('value'), int):
            raise IngestionError('invalid_response', 'Solana returned an invalid native balance.')
        block, _ = transport.solana('getBlock', [anchor['slot'], {'transactionDetails': 'none', 'rewards': False, 'commitment': 'finalized', 'maxSupportedTransactionVersion': 0}])
        if not isinstance(block, dict) or block.get('blockhash') != anchor['block_hash']:
            raise IngestionError('reorg', 'The pinned Solana block changed. Its history needs review.')
        return Page([Record('solana_balance', address + ':' + str(result.get('context', {}).get('slot')), {'address': address, **result}, index)], {}, True)
