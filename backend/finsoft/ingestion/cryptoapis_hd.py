"""Resumable local HD discovery over the single-address Crypto APIs adapter.

Provider counters, rather than zero balances or empty history pages, establish an
unused address. Limits and unavailable counters leave explicit coverage gaps.
"""
from .domain import IngestionError, Page, Record
from .watch_only import derived_address


def prime_page(adapter, source, cursor, transport):
    """Start indexing a bounded prefix of both branches before awaiting it.

    Only individual addresses enter the transport. Already indexed addresses
    are not registered again, and pending indexes are never treated as unused.
    Each registration has a durable cursor, even across a request-budget hold.
    """
    from .cryptoapis import CHAINS, canonical, list_page
    config = source['config']
    prime_limit = config.get('prime_limit') or config['gap_limit']
    position = cursor.get('prime_index', 0)
    branch, index = divmod(position, prime_limit)
    address = derived_address(config, branch, index)
    manage, _, _ = adapter.paths(source)
    paging = cursor.get('prime_cursor', {})
    parameters = {'limit': 50}
    if paging.get('next'):
        parameters['startingAfter'] = paging['next']
    data, fetch = transport.cryptoapis(manage, parameters)
    rows, following_page = list_page(data, paging)
    match = next((r for r in rows if canonical(r.get('address'), config['network']) == canonical(address, config['network'])), None)
    records = []
    if match is not None:
        if match.get('blockchain') != CHAINS[config['network']] or match.get('network') != 'mainnet':
            raise IngestionError('address_scope', 'The provider index belongs to a different mainnet.')
        if match.get('isActive') is not True:
            raise IngestionError('cryptoapis_inactive', 'A locally derived address index is inactive. Review it before resuming.')
        records.append(Record('cryptoapis_address_index', address, {'network': config['network'], 'index': match}, fetch))
    elif following_page:
        return Page([], {**cursor, 'prime_cursor': {'next': following_page, 'seen': paging.get('seen', []) + [following_page]}})
    else:
        response, fetch = transport.cryptoapis(manage, index_address=address)
        value = response.get('item')
        if value is not None and (not isinstance(value, dict) or canonical(value.get('address'), config['network']) != canonical(address, config['network'])):
            raise IngestionError('address_scope', 'The provider did not confirm the individual address registration.')
        records.append(Record('cryptoapis_index_registration', address + ':' + transport.fetches[fetch].requested_at,
                              {'address': address, 'network': config['network'], 'provider_response': response}, fetch))
    records.append(Record('utxo_derivation_reference', address,
                          {'address': address, 'network': config['network'], 'branch': branch, 'index': index,
                           'script_type': config['script_type'], 'scope': 'local_derivation_only_not_history_or_balance_proof'}, fetch))
    return Page(records, {**cursor, 'prime_index': position + 1, 'prime_cursor': {},
                          'prime_complete': position + 1 == 2 * prime_limit})


def address_page(adapter, source, job, stream, transport):
    config, cursor = source['config'], stream['cursor']
    if config.get('prime_gap') and not cursor.get('prime_complete'):
        return prime_page(adapter, source, cursor, transport)
    branch, index = cursor.get('branch', 0), cursor.get('index', 0)
    stage = cursor.get('stage', 'indexing')
    address = derived_address(config, branch, index)
    # Only the child configuration enters the address adapter. No descriptor is
    # copied into request parameters, URLs, registration bodies or raw records.
    child = {**source, 'config': {name: config[name] for name in
             ('network', 'page_size', 'confirmation_lag')}}
    child['config']['address'] = address
    child_stream = {'name': stage, 'cursor': cursor.get('child_cursor', {})}
    if stage == 'indexing':
        page = adapter.index_page(child, child_stream, transport)
    elif stage == 'transactions':
        page = adapter.transactions_page(child, job, child_stream, transport, address_scope=True)
    else:
        page = adapter.state_page(child, job, child_stream, transport)
    following = {**cursor, 'branch': branch, 'index': index, 'stage': stage, 'child_cursor': page.cursor}
    if stage == 'transactions' and page.cursor.get('seen_pages'):
        following['used'] = True
    for record in page.records:
        if record.family == 'utxo_address':
            counts = record.value['statistics']['transactionCounts']
            observed_used = counts['incoming'] + counts['outgoing'] > 0
            if following.get('used') and not observed_used:
                raise IngestionError('history_count_mismatch', 'Crypto APIs reported zero historical transactions for an address whose history contains transactions.')
            following['used'] = following.get('used', False) or observed_used
            following['verified_empty'] = not following['used']
        elif record.family == 'coverage_gap':
            following['statistics_gaps'] = following.get('statistics_gaps', 0) + 1
    if not page.done:
        return Page(page.records, following)
    if stage != 'state':
        following.update(stage='transactions' if stage == 'indexing' else 'state', child_cursor={})
        return Page(page.records, following)

    unused = cursor.get('unused', 0) + 1 if following.get('verified_empty') else 0
    unknown = not following.get('used') and not following.get('verified_empty')
    following['unknown_empty'] = following.get('unknown_empty', 0) + int(unknown)
    following['examined'] = following.get('examined', 0) + 1
    following['unused'] = unused
    exhausted = unused >= config['gap_limit']
    limited = index + 1 >= config['address_limit'] and not exhausted
    following['limit_reached'] = following.get('limit_reached', False) or limited
    # Keep derivation provenance separate from immutable provider transactions.
    derivation = Record('utxo_derived_address', address,
                        {'address': address, 'network': config['network'], 'script_type': config['script_type'],
                         'branch': branch, 'index': index,
                         'history_state': 'used' if following.get('used') else 'unknown_empty' if unknown else 'verified_unused',
                         'cutoff': job['plan']['anchor']}, page.records[-1].fetch_index)
    records = page.records + [derivation]
    if (exhausted or limited) and branch == 1:
        status = ('derived_scan_limit_reached' if following['limit_reached'] else
                  'derived_empty_history_needs_validation' if following['unknown_empty'] else
                  'derived_receive_change_gap_limit')
        return Page(records, following, True, status, False)
    following.update(branch=1 if exhausted or limited else branch,
                     index=0 if exhausted or limited else index + 1,
                     stage='indexing', child_cursor={}, used=False, verified_empty=False,
                     unused=0 if exhausted or limited else unused)
    return Page(records, following)
