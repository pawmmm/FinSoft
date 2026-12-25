"""Validate a smaller request window for an explicitly blocked token scan."""
import hashlib
import re

from .domain import IngestionError, NETWORKS, encode


def narrowed_cursor(source, job, stream, expected_block, expected_span, max_blocks):
    """Change request granularity only; no block, pinned plan or coverage moves."""
    if (any(type(x) is not int for x in (expected_block, expected_span, max_blocks))
            or expected_block < 0 or not 1 <= max_blocks < expected_span <= 10000):
        raise ValueError('Choose a strictly smaller positive log window, at most 10,000 blocks.')
    if (job['status'] != 'blocked' or job['mode'] != 'discover_tokens'
            or job['error_code'] not in ('provider_busy', 'range_limit', 'response_large')):
        raise IngestionError('invalid_job_state', 'Only a blocked token scan with a provider query failure can narrow its request window.')
    config, plan, cursor = source['config'], job['plan'], stream['cursor']
    from .evm_token_history import event_profile
    event_profile(plan)
    network = config.get('network')
    if (source['provider'] not in ('infura', 'evm_public') or network not in NETWORKS
            or 'chain_id' not in NETWORKS[network] or config.get('scope') == 'transactions'
            or job['source_id'] != source['id'] or plan.get('prepared') is not True
            or type(plan.get('anchor', {}).get('chain_id')) is not int
            or plan.get('anchor', {}).get('chain_id') != NETWORKS[network]['chain_id']):
        raise ValueError('The blocked job must retain a prepared EVM mainnet wallet plan.')
    wallets = plan.get('token_wallets')
    if (not isinstance(wallets, list) or not 1 <= len(wallets) <= 128
            or hashlib.sha256(encode(wallets).encode()).hexdigest() != plan.get('token_scope_sha256')
            or any(not isinstance(w, dict) or set(w) != {'source_id', 'address', 'from_block'}
                   or not isinstance(w['source_id'], str)
                   or not re.fullmatch(r'0x[0-9a-fA-F]{40}', str(w['address']))
                   or type(w['from_block']) is not int or w['from_block'] < 0 for w in wallets)
            or source['id'] not in {w['source_id'] for w in wallets}):
        raise ValueError('The frozen token-wallet scope does not match the blocked plan.')
    bounds = plan.get('ranges', {}).get('token_history')
    if (not isinstance(bounds, list) or len(bounds) != 2
            or any(type(x) is not int for x in bounds) or not 0 <= bounds[0] <= expected_block <= bounds[1]
            or stream['name'] != 'token_history' or stream['status'] not in ('queued', 'running')
            or not isinstance(cursor, dict) or set(cursor) != {'block', 'span'}
            or any(type(x) is not int for x in cursor.values())
            or cursor != {'block': expected_block, 'span': expected_span}):
        raise IngestionError('cursor_changed', 'The blocked token page no longer matches the expected block and window.')
    return {'block': expected_block, 'span': max_blocks}
