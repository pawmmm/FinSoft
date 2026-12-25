"""Local mainnet public-key validation and individual receive/change derivation.

Extended keys are inputs to local arithmetic only. Transport accepts the resulting
individual addresses, never this module's descriptors or extended keys.
"""
import hashlib

from embit import base58, bech32, bip32, hashes, networks, script

from .domain import IngestionError

PUBLIC_VERSIONS = {
    'bitcoin': {0x0488B21E: {'legacy', 'nested_segwit', 'native_segwit'},
                0x049D7CB2: {'nested_segwit'}, 0x04B24746: {'native_segwit'}},
    'litecoin': {0x0488B21E: {'legacy', 'nested_segwit', 'native_segwit'},
                 0x019DA462: {'legacy'}, 0x01B26EF6: {'nested_segwit'},
                 0x04B24746: {'native_segwit'}},
    'bitcoin_cash': {0x0488B21E: {'legacy'}},
}
LITECOIN = {**networks.NETWORKS['main'], 'p2pkh': b'\x30', 'p2sh': b'\x32', 'bech32': 'ltc'}
ALPHABET = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l'


def account_key(value, network, script_type):
    try:
        if not isinstance(value, str) or not 100 <= len(value) <= 120:
            raise ValueError
        raw = base58.decode_check(value)
        allowed = PUBLIC_VERSIONS.get(network, {}).get(int.from_bytes(raw[:4], 'big'), set())
        if len(raw) != 78 or raw[45] not in (2, 3) or script_type not in allowed:
            raise ValueError
        # Normalize only the serialization version for embit. Keep the original
        # key/version as local provenance; this does not change the derived keys.
        key = bip32.HDKey.from_base58(base58.encode_check(networks.NETWORKS['main']['xpub'] + raw[4:]))
        if key.is_private or key.depth != 3 or not key.child_number & 0x80000000:
            raise ValueError
        return key
    except Exception:
        raise IngestionError('watch_only_required', 'A supported mainnet account extended public key and matching address type are required.') from None


def node_identity(value, network, script_type):
    key = account_key(value, network, script_type)
    # Chain code and compressed public key determine public child derivation.
    # Network/script type are separate parts of a source identity.
    return hashlib.sha256(key.chain_code + key.key.sec()).hexdigest()


def cashaddr_p2pkh(public_key_hash):
    if not isinstance(public_key_hash, bytes) or len(public_key_hash) != 20:
        raise IngestionError('address_encoding', 'Only standard 20-byte Bitcoin Cash public-key hashes are supported.')
    prefix = 'bitcoincash'
    payload = bech32.convertbits(bytes([0]) + public_key_hash, 8, 5, True)
    values = [ord(c) & 31 for c in prefix] + [0] + payload + [0] * 8
    checksum = 1
    for value in values:
        high = checksum >> 35
        checksum = ((checksum & 0x07FFFFFFFF) << 5) ^ value
        for bit, generator in enumerate((0x98F2BC8E61, 0x79B76D99E2, 0xF33E5FB3C4, 0xAE2EABE2A8, 0x1E4F43E470)):
            if high & (1 << bit):
                checksum ^= generator
    checksum ^= 1
    suffix = [(checksum >> (5 * (7 - index))) & 31 for index in range(8)]
    return prefix + ':' + ''.join(ALPHABET[n] for n in payload + suffix)


def derived_address(config, branch, index):
    if type(branch) is not int or branch not in (0, 1) or type(index) is not int or not 0 <= index < 2**31:
        raise IngestionError('derivation_range', 'Only non-hardened receive/change address derivation is supported.')
    network, script_type = config['network'], config.get('script_type', 'native_segwit')
    account = account_key(config['xpub'], network, script_type)
    child = account.derive([branch, index]).key
    if network == 'bitcoin_cash':
        return cashaddr_p2pkh(hashes.hash160(child.sec()))
    params = networks.NETWORKS['main'] if network == 'bitcoin' else LITECOIN
    output = (script.p2pkh(child) if script_type == 'legacy' else
              script.p2sh(script.p2wpkh(child)) if script_type == 'nested_segwit' else script.p2wpkh(child))
    return output.address(params)
