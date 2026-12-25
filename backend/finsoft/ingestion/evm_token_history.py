"""Direct, grouped event discovery with frozen wallet, event and block scopes.

ERC-20/ERC-721 Transfer, ERC-1155 and canonical WETH9 events are candidates.
Transaction/receipt/block verification supplies execution evidence separately.
This does not cover every token standard, protocol, native transfer or valuation.
"""
import hashlib
import re

from .domain import IngestionError, LogQueryUnavailable, Page, Record, encode
from .providers import TRANSFER, hash_value, hexint

WETH9 = '0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2'
DEPOSIT = '0xe1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c'
WITHDRAWAL = '0x7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65'
SINGLE = '0xc3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62'
BATCH = '0x4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb'
SCOPE = 'ERC-20/ERC-721 Transfer events and Ethereum WETH9 Deposit/Withdrawal only; other token standards, protocols, native history, issuer identity, valuation and costs remain separate.'
PROFILE = 'transfer_weth_erc1155_v1'
PROFILE_SCOPE = 'ERC-20/ERC-721 Transfer, ERC-1155 TransferSingle/TransferBatch and Ethereum WETH9 Deposit/Withdrawal only; other token standards, protocols, native history, issuer identity, valuation and costs remain separate.'
# Observed limits of the configured Infura endpoints, not protocol limits.
INFURA_SPANS = {'binance-smart-chain': 5000, 'monad': 1000}


def event_profile(plan):
    """An absent profile preserves old jobs exactly; unknown scopes fail closed."""
    explicit = 'token_event_profile' in plan
    profile = plan.get('token_event_profile')
    scope = PROFILE_SCOPE if explicit else SCOPE
    anchor = plan.get('anchor')
    if (explicit and profile != PROFILE
            or 'token_history_scope' in plan and plan['token_history_scope'] != scope
            or isinstance(anchor, dict) and ('token_event_profile' in anchor) != explicit
            or isinstance(anchor, dict) and explicit and anchor['token_event_profile'] != profile
            or plan.get('prepared') is True and explicit and not isinstance(anchor, dict)):
        raise IngestionError('token_event_profile', 'The saved token event profile is unknown or differs from its pinned anchor.')
    return profile


def erc1155_shape(topics, data):
    """Bound canonical event ABI before retaining a candidate, without valuing it."""
    if (len(topics) != 4 or any(not re.fullmatch(r'0x0{24}[0-9a-fA-F]{40}', t) for t in topics[1:])
            or not isinstance(data, str) or len(data) > 2 + 2 * (128 + 64 * 64)
            or not re.fullmatch(r'0x(?:[0-9a-fA-F]{64})*', data)):
        return False
    if topics[0].lower() == SINGLE:
        return len(data) == 130
    words = [int(data[i:i + 64], 16) for i in range(2, len(data), 64)]
    if len(words) < 4 or words[0] != 64:
        return False
    count = words[2]
    return (count <= 64 and len(words) == 4 + 2 * count and words[1] == 96 + 32 * count
            and words[3 + count] == count)


def wallet_plan(repository, source, source_ids):
    if source['provider'] not in ('infura', 'evm_public') or source['config'].get('scope') == 'transactions':
        raise ValueError('Token-history discovery requires an EVM wallet source')
    identifiers = set(source_ids or [source['id']])
    if source['id'] not in identifiers:
        raise ValueError('The token-history group must include its selected source')
    wallets = []
    for identifier in sorted(identifiers):
        member = repository.source(identifier)
        if (member['provider'] != source['provider'] or member['credential_id'] != source['credential_id']
                or member['config'].get('network') != source['config']['network']
                or member['config'].get('scope') == 'transactions'
                or member['config'].get('from_block') != source['config']['from_block']):
            raise ValueError('Grouped token wallets must share a provider, credential, mainnet and start block')
        wallets.append({'source_id': identifier, 'address': member['config']['address'],
                        'from_block': member['config']['from_block']})
    fingerprint = hashlib.sha256(encode(wallets).encode()).hexdigest()
    return {'token_wallets': wallets, 'token_scope_sha256': fingerprint,
            'token_event_profile': PROFILE, 'token_history_scope': PROFILE_SCOPE}


def page(source, job, stream, transport):
    plan, cursor = job['plan'], stream['cursor']
    profile = event_profile(plan)
    start, end = plan['ranges'][stream['name']]
    network = source['config']['network']
    default_span = INFURA_SPANS.get(network, 10000) if source['provider'] == 'infura' else 10000
    first, span = cursor.get('block', start), cursor.get('span', default_span)
    if type(first) is not int or type(span) is not int or not start <= first <= end or not 1 <= span <= 10000:
        raise IngestionError('invalid_cursor', 'The saved token-history block range is invalid.')
    wallets = plan['token_wallets']
    if hashlib.sha256(encode(wallets).encode()).hexdigest() != plan['token_scope_sha256']:
        raise IngestionError('token_scope_changed', 'The frozen token wallet scope no longer matches this job.')
    owners = sorted({'0x' + '0' * 24 + row['address'][2:] for row in wallets})
    predicates = 2 + (network == 'ethereum') + (2 if profile else 0)
    window_count = min(4, 16 // predicates)
    windows = [(low, min(end, low + span - 1)) for low in range(first, min(end + 1, first + window_count * span), span)]
    queries = []
    for low, high in windows:
        common = {'fromBlock': hex(low), 'toBlock': hex(high)}
        queries.extend([{**common, 'topics': [TRANSFER, owners]},
                        {**common, 'topics': [TRANSFER, None, owners]}])
        if network == 'ethereum':
            queries.append({**common, 'address': WETH9, 'topics': [[DEPOSIT, WITHDRAWAL], owners]})
        if profile:
            queries.extend([{**common, 'topics': [[SINGLE, BATCH], None, owners]},
                            {**common, 'topics': [[SINGLE, BATCH], None, None, owners]}])
    records, seen = [], {}
    try:
        for query, (values, fetch) in zip(queries, transport.rpc_logs_batch(network, queries)):
            if not isinstance(values, list):
                raise IngestionError('invalid_response', 'Token-history logs must be a list.')
            if len(values) >= 10000:
                raise IngestionError('range_limit', 'The token log response reached its result cap.')
            low, high = int(query['fromBlock'], 16), int(query['toBlock'], 16)
            wanted, found_owner_at = query['topics'][0], len(query['topics']) - 1
            signatures = wanted if isinstance(wanted, list) else [wanted]
            for value in values:
                if not isinstance(value, dict) or value.get('removed') is not False:
                    raise IngestionError('removed_log', 'A pending or removed token log cannot advance the pinned range.')
                topics, address = value.get('topics'), str(value.get('address', '')).lower()
                weth = 'address' in query
                nft = signatures == [SINGLE, BATCH]
                if (not isinstance(topics, list) or len(topics) not in ((4,) if nft else (2,) if weth else (3, 4))
                        or any(not isinstance(topic, str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}', topic) for topic in topics)
                        or topics[0].lower() not in signatures or topics[found_owner_at].lower() not in owners
                        or not re.fullmatch(r'0x[0-9a-f]{40}', address) or weth and address != WETH9
                        or (not erc1155_shape(topics, value.get('data')) if nft else
                            not re.fullmatch(r'0x[0-9a-fA-F]{64}' if weth or len(topics) == 3 else r'0x', str(value.get('data', ''))))):
                    raise IngestionError('log_filter', 'A token log does not match the requested event, wallet or ABI shape.')
                tx_hash, block_hash = hash_value(value.get('transactionHash')), hash_value(value.get('blockHash'))
                height, index = hexint(value.get('blockNumber')), hexint(value.get('logIndex'))
                if not low <= height <= high:
                    raise IngestionError('log_range', 'A token log lies outside its requested block window.')
                identity = f"{plan['anchor']['chain_id']}:{tx_hash}:{index}:{block_hash}"
                fingerprint = encode(value)
                if identity in seen:
                    if seen[identity] != fingerprint:
                        raise IngestionError('log_conflict', 'Conflicting token logs share the same canonical identity.')
                    continue
                seen[identity] = fingerprint
                records.append(Record('evm_log', identity, value, fetch, tx_hash, height))
    except IngestionError as error:
        if (error.code != 'range_limit' and not isinstance(error, LogQueryUnavailable)) or span == 1:
            raise
        return Page([], {'block': first, 'span': max(1, span // 2)}, checkpoint=False)
    last = windows[-1][1]
    done = last == end
    if done:
        anchor = plan['anchor']
        profile_identity = f'{profile}:' if profile else ''
        records.append(Record('evm_token_history_range', f"{anchor['chain_id']}:{profile_identity}{plan['token_scope_sha256']}:{start}:{end}:{anchor['block_hash']}",
            {'network': network, **anchor, 'range_start': start, 'range_end': end,
             'wallets': wallets, 'scope': PROFILE_SCOPE if profile else SCOPE}, len(transport.fetches) - 1, block_number=end))
    # a window narrowed for one difficult range widens again, page by page
    following = span if done else min(default_span, span * 2) if span < default_span else span
    return Page(records, {'block': last + 1, 'span': following}, done, 'token_transfer_event_range_only', True)
