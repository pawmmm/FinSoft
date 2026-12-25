"""CIP-19 mainnet Shelley address bytes, including unused base addresses.

Cardano Bech32 permits base addresses longer than Bitcoin's 90-character cap.
Stake association is not proof of control of another payment credential.
"""
from embit import bech32


def encode(hrp, raw):
    return bech32.bech32_encode(bech32.Encoding.BECH32, hrp, bech32.convertbits(raw, 8, 5, True))


def decode(value):
    if not isinstance(value, str) or not 15 <= len(value) <= 200 or value != value.lower():
        raise ValueError('Expected a bounded canonical Cardano address')
    marker = value.rfind('1')
    if marker < 1 or marker + 7 > len(value) or any(c not in bech32.CHARSET for c in value[marker + 1:]):
        raise ValueError('Invalid Cardano Bech32 encoding')
    hrp = value[:marker]; data = [bech32.CHARSET.index(c) for c in value[marker + 1:]]
    if hrp not in ('addr', 'stake') or bech32.bech32_verify_checksum(hrp, data) != bech32.Encoding.BECH32:
        raise ValueError('Invalid Cardano mainnet prefix or checksum')
    decoded = bech32.convertbits(data[:-6], 5, 8, False)
    if decoded is None or not decoded:
        raise ValueError('Invalid Cardano address padding')
    raw = bytes(decoded); kind, network = raw[0] >> 4, raw[0] & 15
    if network != 1:
        raise ValueError('Only Cardano mainnet addresses are supported')
    if hrp == 'stake':
        if kind not in (14, 15) or len(raw) != 29:
            raise ValueError('Invalid Cardano reward address schema')
        return {'kind': kind, 'raw': raw, 'stake_kind': 'key' if kind == 14 else 'script', 'stake_hash': raw[1:].hex()}
    if kind in (0, 1, 2, 3):
        if len(raw) != 57:
            raise ValueError('Invalid Cardano base address length')
        stake_kind = 'key' if kind in (0, 1) else 'script'
        reward = encode('stake', bytes([0xe1 if stake_kind == 'key' else 0xf1]) + raw[29:])
        return {'kind': kind, 'raw': raw, 'payment_kind': 'key' if kind in (0, 2) else 'script',
                'payment_hash': raw[1:29].hex(), 'stake_kind': stake_kind, 'stake_hash': raw[29:].hex(),
                'stake_address': reward}
    if kind in (6, 7) and len(raw) == 29:
        return {'kind': kind, 'raw': raw, 'payment_kind': 'key' if kind == 6 else 'script', 'payment_hash': raw[1:].hex()}
    if kind in (4, 5) and 32 <= len(raw) <= 59:
        offset = 29
        for _ in range(3):
            count, found = 0, 0
            while True:
                if offset >= len(raw) or count == 10:
                    raise ValueError('Invalid Cardano pointer address')
                byte = raw[offset]; offset += 1; count += 1
                if count == 1 and byte == 128:
                    raise ValueError('Noncanonical Cardano pointer')
                found = found * 128 + (byte & 127)
                if found >= 2**64:
                    raise ValueError('Cardano pointer exceeds uint64')
                if byte < 128: break
        if offset != len(raw):
            raise ValueError('Trailing Cardano pointer bytes')
        return {'kind': kind, 'raw': raw, 'payment_kind': 'key' if kind == 4 else 'script',
                'payment_hash': raw[1:29].hex(), 'stake_pointer_requires_lookup': True}
    raise ValueError('Unsupported or malformed Cardano address type')


def stake_address(payment):
    return decode(payment).get('stake_address')
