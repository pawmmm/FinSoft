"""Pinned token contract/scale/balance observations; no economic postings.

Decimals are optional and observed only at this block. The contract's identity,
historical scale, economic value and complete event history remain separate.
"""
import hashlib
import json
import re

from .domain import IngestionError, Page, Record

DECIMALS = '0x313ce567'
BALANCE_OF = '0x70a08231'


def uint256(value):
    if not isinstance(value, str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}', value):
        raise ValueError('Expected exactly one ABI uint256 word')
    return int(value, 16)


def page(source, job, stream, transport):
    plan, cursor = job['plan'], stream['cursor']
    candidates = plan['token_contracts']
    index = cursor.get('contract_index', 0)
    if type(index) is not int or not 0 <= index <= len(candidates):
        raise IngestionError('invalid_cursor', 'The saved token-contract cursor is invalid.')
    if index == len(candidates):
        return Page([], {'contract_index': index, 'contract_count': len(candidates)}, True,
                    'token_contract_states_only' if candidates else 'no_known_token_contracts', False)
    network = source['config']['network']; owner = source['config']['address']
    anchor = plan['anchor']; height = anchor['block_number']
    candidate = candidates[index]; contract = candidate['contract']
    common = {'network': network, 'chain_id': anchor['chain_id'], 'address': owner,
              'contract': contract, 'block_number': height, 'block_hash': anchor['block_hash'],
              'candidate_record_ids': candidate['candidate_record_ids'],
              'candidate_record_count': candidate['candidate_record_count']}
    key = f"{anchor['chain_id']}:{owner}:{contract}:{anchor['block_hash']}"
    records = []
    def gap(reason, fetch):
        records.append(Record('coverage_gap', key+':'+reason, {**common, 'reason': reason,
            'scope': 'Known contract state only; no full token history or valuation inferred'}, fetch,
            block_number=height))
    def call(data):
        try:
            return transport.rpc(network, 'eth_call', [{'to': contract, 'data': data}, hex(height)])
        except IngestionError as error:
            if error.code != 'rpc_rejected' or error.retryable or not transport.fetches:
                raise
            failure = json.loads(transport.fetches[-1].body).get('error', {})
            # A contract may omit an optional getter. Method/access/parameter
            # denial must not be repeated for every contract in the wallet.
            if (not isinstance(failure, dict) or failure.get('code') not in (3, -32000, -32015)
                    or 'revert' not in str(failure.get('message', '')).lower()):
                raise
            return None, len(transport.fetches)-1

    code, code_fetch = transport.rpc(network, 'eth_getCode', [contract, hex(height)])
    if not isinstance(code, str) or not re.fullmatch(r'0x(?:[0-9a-fA-F]{2})+', code):
        gap('token_contract_code_unavailable_at_observation', code_fetch)
    else:
        code_hash = hashlib.sha256(bytes.fromhex(code[2:])).hexdigest()
        records.append(Record('evm_token_contract', key, {**common, 'code_sha256': code_hash,
            'scope': 'Observed contract code only; proxy/issuer/history identity not established'}, code_fetch, block_number=height))
        scale, scale_fetch = call(DECIMALS)
        try:
            decimals = uint256(scale)
            if decimals > 255: raise ValueError('ERC-20 decimals must fit uint8')
        except ValueError:
            decimals = None
            gap('token_decimals_unverified_at_observation', scale_fetch)
        else:
            records.append(Record('evm_token_metadata', key, {**common, 'decimals': decimals,
                'code_sha256': code_hash, 'scale_scope': 'observed_block_only'}, scale_fetch, block_number=height))
        value, balance_fetch = call(BALANCE_OF + '0'*24 + owner[2:])
        try:
            balance = uint256(value)
        except ValueError:
            gap('token_balance_unverified_at_observation', balance_fetch)
        else:
            records.append(Record('evm_token_balance', key, {**common, 'balance_raw': str(balance),
                'decimals_at_observation': decimals, 'code_sha256': code_hash,
                'quantity_unit': 'integer_base_units', 'scale_scope': 'observed_block_only',
                'scope': 'Contract-reported balance at pinned block; historical coverage and issuer/value remain unverified'},
                balance_fetch, block_number=height))
    return Page(records, {'contract_index': index+1, 'contract_count': len(candidates)}, False,
                'token_contract_states_only', False)
