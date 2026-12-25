"""Published CIP-19 vectors and unused-address discovery prerequisites."""
import pytest
from finsoft.cardano_address import decode, encode, stake_address

BASE = 'addr1qx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgse35a3x'
SCRIPT_PAYMENT = 'addr1z8phkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gten0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgs9yc0hh'
SCRIPT_STAKE = 'addr1yx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzerkr0vd4msrxnuwnccdxlhdjar77j6lg0wypcc9uar5d2shs2z78ve'
KEY_REWARD = 'stake1uyehkck0lajq8gr28t9uxnuvgcqrc6070x3k9r8048z8y5gh6ffgw'
SCRIPT_REWARD = 'stake178phkx6acpnf78fuvxn0mkew3l0fd058hzquvz7w36x4gtcccycj5'


def test_published_long_base_addresses_derive_their_stake_credentials_locally():
    assert len(BASE) > 90 and stake_address(BASE) == KEY_REWARD
    assert stake_address(SCRIPT_PAYMENT) == KEY_REWARD
    assert stake_address(SCRIPT_STAKE) == SCRIPT_REWARD
    assert decode(SCRIPT_PAYMENT)['payment_kind'] == 'script'
    assert decode(SCRIPT_STAKE)['stake_kind'] == 'script'


@pytest.mark.parametrize('address', [
    'addr1vx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzers66hrl8',
    'addr1gx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer5pnz75xxcrzqf96k',
])
def test_enterprise_and_pointer_addresses_do_not_invent_a_reward_account(address):
    assert stake_address(address) is None


@pytest.mark.parametrize('value', [BASE[:-1]+'q', BASE.upper(), 'addr1'+'q'*98,
    encode('addr', bytes([0]) + bytes(56)), encode('addr', bytes([1]) + bytes(55)),
    encode('addr', bytes([0xe1]) + bytes(28)), encode('stake', bytes([1]) + bytes(56))])
def test_bad_checksum_network_lengths_and_schema_are_rejected(value):
    with pytest.raises(ValueError): decode(value)
