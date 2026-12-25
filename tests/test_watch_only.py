"""Local-only public account derivation; published vectors and privacy guards."""
import pytest

from embit import base58, bip32, bip39, networks

from finsoft.ingestion.configuration import UtxoConfig
from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.watch_only import account_key, cashaddr_p2pkh, derived_address, node_identity

MNEMONIC = 'abandon ' * 11 + 'about'


def account(purpose, coin=0, version='xpub'):
    root = bip32.HDKey.from_seed(bip39.mnemonic_to_seed(MNEMONIC))
    key = root.derive([purpose + 2**31, coin + 2**31, 2**31]).to_public()
    versions = {'Mtub': bytes.fromhex('01b26ef6'), **networks.NETWORKS['main']}
    return key.to_base58(version=versions[version])


def test_bip84_published_first_receive_and_change_vectors():
    cfg = {'network': 'bitcoin', 'xpub': account(84, version='zpub'), 'script_type': 'native_segwit'}
    assert derived_address(cfg, 0, 0) == 'bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu'
    assert derived_address(cfg, 1, 0) == 'bc1q8c6fshw2dlwun7ekn9qwf37cu2rn755upcp6el'


def test_nested_segwit_mainnet_first_receive_vector():
    cfg = {'network': 'bitcoin', 'xpub': account(49, version='ypub'), 'script_type': 'nested_segwit'}
    assert derived_address(cfg, 0, 0) == '37VucYSaXLCAsxYyAPfbSi9eh4iEcbShgf'


def test_cashaddr_published_hash_vector():
    assert cashaddr_p2pkh(bytes.fromhex('211b74ca4686f81efda5641767fc84ef16dafe0b')) == 'bitcoincash:qqs3kax2g6r0s8ha54jpwelusnh3dkh7pvu23rzrru'


def test_litecoin_mtub_and_native_profiles_keep_explicit_coin_context():
    nested = {'network': 'litecoin', 'xpub': account(49, 2, 'Mtub'), 'script_type': 'nested_segwit'}
    native = {'network': 'litecoin', 'xpub': account(84, 2, 'zpub'), 'script_type': 'native_segwit'}
    address = derived_address(nested, 0, 0)
    assert base58.decode_check(address)[0] == 50
    assert derived_address(native, 0, 0).startswith('ltc1q')
    assert address != derived_address(nested, 1, 0)
    with pytest.raises(IngestionError):
        derived_address({**nested, 'network': 'bitcoin'}, 0, 0)


def test_key_identity_ignores_encoding_but_address_policy_remains_distinct():
    key = account(84)
    raw = base58.decode_check(key)
    zpub = base58.encode_check(bytes.fromhex('04b24746') + raw[4:])
    assert node_identity(key, 'bitcoin', 'native_segwit') == node_identity(zpub, 'bitcoin', 'native_segwit')
    assert derived_address({'network':'bitcoin','xpub':key,'script_type':'legacy'},0,0) != derived_address({'network':'bitcoin','xpub':key,'script_type':'native_segwit'},0,0)


@pytest.mark.parametrize('branch,index', [(True,0),(0,True),(2,0),(0,-1),(0,2**31)])
def test_only_normal_receive_change_paths_are_derived(branch,index):
    with pytest.raises(IngestionError):
        derived_address({'network':'bitcoin','xpub':account(84),'script_type':'native_segwit'},branch,index)


@pytest.mark.parametrize('case', ['private','testnet','master','multisig','mismatched_script','checksum'])
def test_unsupported_or_spending_material_is_rejected(case):
    key=account(84,version='zpub')
    if case=='private':
        key=bip32.HDKey.from_seed(bytes(32)).derive([2**31,2**31,2**31]).to_base58()
    elif case=='testnet':
        key=base58.encode_check(bytes.fromhex('045f1cf6')+base58.decode_check(key)[4:])
    elif case=='master':
        key=bip32.HDKey.from_seed(bytes(32)).to_public().to_base58()
    elif case=='multisig':
        key=base58.encode_check(bytes.fromhex('02aa7ed3')+base58.decode_check(key)[4:])
    elif case=='checksum':
        key=key[:-1]+('1' if key[-1]!='1' else '2')
    with pytest.raises(IngestionError):
        account_key(key,'bitcoin','legacy' if case=='mismatched_script' else 'native_segwit')


def test_bitcoin_source_accepts_explicit_nested_profile_without_changing_old_default():
    nested=UtxoConfig.model_validate({'network':'bitcoin','xpub':account(49,version='ypub'),'script_type':'nested_segwit'})
    assert nested.script_type=='nested_segwit'
    assert UtxoConfig.model_validate({'network':'bitcoin','xpub':account(84)}).script_type=='native_segwit'
    # Litecoin keys are discovered locally through the keyless Esplora index; Dash and Zcash stay address-only
    assert UtxoConfig.model_validate({'network':'litecoin','xpub':account(49,2,'Mtub'),'script_type':'nested_segwit'}).xpub
    with pytest.raises(ValueError):
        UtxoConfig.model_validate({'network':'dash','xpub':account(49,2,'Mtub'),'script_type':'nested_segwit'})
