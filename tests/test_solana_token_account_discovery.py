"""Historical owner and program scope cannot hide or invent token accounts."""
from copy import deepcopy

from embit import base58
import pytest

from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.solana import TOKEN_PROGRAMS, token_account_references

OWNER, OTHER, ACCOUNT, CLOSED = [base58.encode(bytes([n])*32) for n in range(1, 5)]


def test_balance_and_legacy_closed_accounts_share_one_scoped_discovery_path():
    original = {'transaction': {'message': {'accountKeys': [OWNER, ACCOUNT], 'instructions': []}},
        'meta': {'preTokenBalances': [{'owner': OWNER, 'accountIndex': 1}],
                 'postTokenBalances': [{'owner': OWNER, 'accountIndex': 1}],
                 'innerInstructions': [{'instructions': [{'programId': TOKEN_PROGRAMS[0], 'parsed': {
                     'type': 'closeAccount', 'info': {'owner': OWNER, 'account': CLOSED}}}]}]}}
    saved = deepcopy(original); refs = token_account_references(original, OWNER, 'signature', 3)
    assert {r.external_id for r in refs} == {ACCOUNT, CLOSED} and len(refs) == 2
    assert all(r.fetch_index == 3 and r.value['owner'] == OWNER and r.value['discovered_in'] == 'signature' for r in refs)
    assert original == saved


@pytest.mark.parametrize('foreign', ['owner', 'program'])
def test_foreign_owner_or_non_token_instruction_does_not_register_a_controlled_account(foreign):
    value = {'transaction': {'message': {'accountKeys': [OWNER], 'instructions': [{
        'programId': TOKEN_PROGRAMS[0] if foreign == 'owner' else OTHER,
        'parsed': {'type': 'initializeAccount3', 'info': {'owner': OTHER if foreign == 'owner' else OWNER, 'account': ACCOUNT}}}]}}, 'meta': {}}
    assert token_account_references(value, OWNER, 'signature', 0) == []


@pytest.mark.parametrize('position', [True, -1, 2, '1', None])
def test_invalid_owned_balance_position_is_not_treated_as_missing_history(position):
    value = {'transaction': {'message': {'accountKeys': [OWNER, ACCOUNT]}},
             'meta': {'preTokenBalances': [{'owner': OWNER, 'accountIndex': position}]}}
    with pytest.raises(IngestionError, match='position'): token_account_references(value, OWNER, 'signature', 0)
