"""Small pure helpers for synthetic chain fixtures in ingestion tests."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import re


def address(value):
    if not isinstance(value, str) or not re.fullmatch(r'0x[0-9a-fA-F]{40}', value):
        raise ValueError('Expected a complete EVM address')
    return value.lower()


def raw(value, length=None):
    result = bytes.fromhex(value[2:])
    if length is not None and len(result) != length:
        raise ValueError('Original EVM bytes have the wrong selected width')
    return result


def number(value):
    if isinstance(value, (bool, float)) or value is None:
        raise ValueError('An exact decimal string or integer is required')
    return Decimal(value)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def word(value):
    if type(value) is not int or not 0 <= value < 2**256:
        raise ValueError('Expected an unsigned uint256')
    return value.to_bytes(32, 'big')


def address_word(value):
    return bytes(12) + raw(address(value), 20)


def stamp(value, milliseconds=False):
    if isinstance(value, str) and ('T' in value or ' ' in value):
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')
    epoch = number(value)
    if milliseconds:
        epoch /= 1000
    micros = epoch * 1000000
    if micros != micros.to_integral_value():
        raise ValueError('Timestamp precision exceeds supported microseconds')
    return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=int(micros))).isoformat(timespec='microseconds')


def identity(*values):
    return hashlib.sha256(encode(values).encode()).hexdigest()


def erc1155_data(pairs, batch=False):
    """Canonical ABI data for TransferSingle (id, value) or TransferBatch (ids[], values[])."""
    if not batch:
        (token_id, amount), = pairs
        return word(token_id) + word(amount)
    ids, values = [i for i, _ in pairs], [n for _, n in pairs]
    first = b''.join(map(word, [len(ids), *ids]))
    second = b''.join(map(word, [len(values), *values]))
    return word(64) + word(64 + len(first)) + first + second
