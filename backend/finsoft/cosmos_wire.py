"""Explicit Cosmos SDK protobuf schemas and exact event attributes.

Wire bytes are evidence, not signature verification or a tax classification.
Only the selected, single-message bank/staking schemas are decoded here.
"""
import base64
import hashlib
import re

from .protobuf_wire import one, parse, repeated, text, uint

DENOM = r'[A-Za-z][A-Za-z0-9/:._-]{2,255}'
AMOUNT = r'(?:0|[1-9][0-9]*)'
SEND = '/cosmos.bank.v1beta1.MsgSend'
MULTISEND = '/cosmos.bank.v1beta1.MsgMultiSend'
DELEGATE = '/cosmos.staking.v1beta1.MsgDelegate'
UNDELEGATE = '/cosmos.staking.v1beta1.MsgUndelegate'
REWARD = '/cosmos.distribution.v1beta1.MsgWithdrawDelegatorReward'


def unsigned(value):
    if not isinstance(value, str) or not re.fullmatch(AMOUNT, value):
        raise ValueError('Expected an exact unsigned Cosmos integer string')
    return int(value)


def coin(raw):
    fields = parse(raw)
    denom, amount = text(fields, 1), text(fields, 2)
    if not isinstance(denom, str) or not re.fullmatch(DENOM, denom):
        raise ValueError('Invalid Cosmos coin denomination')
    return denom, unsigned(amount)


def coins(parts):
    result = {}
    for raw in parts:
        denom, amount = coin(raw)
        if denom in result:
            raise ValueError('Duplicate Cosmos coin denomination')
        result[denom] = amount
    return result


def coins_text(value):
    if value == '':
        return {}
    if not isinstance(value, str):
        raise ValueError('Expected Cosmos event coin text')
    result = {}
    for part in value.split(','):
        found = re.fullmatch('(' + AMOUNT + ')(' + DENOM + ')', part)
        if not found or found[2] in result:
            raise ValueError('Invalid or repeated Cosmos event denomination')
        result[found[2]] = int(found[1])
    return result


def attributes(event):
    # Older ABCI JSON encodes keys/values as bytes; modern responses use text.
    # Decode only when the decoded key is a known schema field. A plain value
    # such as "mode" must never be mistaken for arbitrary base64 bytes.
    known = {'spender', 'receiver', 'sender', 'recipient', 'amount', 'validator',
             'delegator', 'completion_time', 'new_shares', 'address', 'power',
             'reason', 'jailed', 'burned_coins', 'mode', 'msg_index', 'infraction_height'}
    result = {}
    for item in event.get('attributes', []):
        key, value = item['key'], item['value']
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError('Cosmos event attributes must be text')
        if key not in known:
            try:
                decoded = base64.b64decode(key, validate=True).decode('utf-8')
            except (ValueError, UnicodeError):
                decoded = None
            if decoded in known:
                key, value = decoded, base64.b64decode(value, validate=True).decode('utf-8')
        if key in result:
            raise ValueError('Duplicate Cosmos event attribute')
        result[key] = value
    return result


def decode_transaction(encoded):
    raw = base64.b64decode(encoded, validate=True)
    fields = parse(raw)
    body, auth = parse(one(fields, 1)), parse(one(fields, 2))
    messages = repeated(body, 1)
    if len(messages) != 1 or len(repeated(auth, 1)) != 1 or len(repeated(fields, 3)) != 1:
        raise ValueError('Cosmos multi-message or multi-signer sequencing requires review')
    wrapped = parse(messages[0])
    kind, value = text(wrapped, 1), parse(one(wrapped, 2))
    message = {'type_url': kind}
    if kind in (SEND, DELEGATE, UNDELEGATE):
        message.update(actor=text(value, 1), target=text(value, 2), amounts=coins(repeated(value, 3)))
    elif kind == MULTISEND:
        def participants(number):
            return [{'address': text(entry, 1), 'amounts': coins(repeated(entry, 2))}
                    for raw in repeated(value, number) for entry in [parse(raw)]]
        message.update(inputs=participants(1), outputs=participants(2))
        if len(message['inputs']) != 1:
            raise ValueError('MultiSend signer/input attribution requires review')
        message['actor'] = message['inputs'][0]['address']
    elif kind == REWARD:
        message.update(actor=text(value, 1), target=text(value, 2))
    else:
        raise ValueError('Unsupported Cosmos message schema')
    if not isinstance(message['actor'], str) or not message['actor']:
        raise ValueError('Cosmos message actor is missing')
    fee = parse(one(auth, 2, default=b''))
    if text(fee, 4) or one(auth, 3) is not None:
        raise ValueError('Fee-grant or separate tip attribution requires review')
    return {'hash': hashlib.sha256(raw).hexdigest().upper(), 'raw': raw,
            'message': message, 'fee': coins(repeated(fee, 1)),
            'fee_payer': text(fee, 3) or message['actor']}


def completion_ns(encoded_result):
    """TxMsgData old MsgData or new Any MsgUndelegateResponse Timestamp."""
    fields = parse(base64.b64decode(encoded_result, validate=True))
    dates = []
    for field in (1, 2):
        for raw in repeated(fields, field):
            wrapped = parse(raw)
            expected = UNDELEGATE + ('Response' if field == 2 else '')
            if text(wrapped, 1) != expected:
                raise ValueError('Unexpected Cosmos unbond response schema')
            date = parse(one(parse(one(wrapped, 2)), 1))
            seconds, nanos = uint(date, 1), uint(date, 2)
            if nanos >= 10**9:
                raise ValueError('Invalid protobuf Timestamp nanoseconds')
            dates.append(seconds * 10**9 + nanos)
    if not dates or len(set(dates)) != 1:
        raise ValueError('Cosmos unbond completion time is missing or conflicting')
    return dates[0]


def delegation(raw):
    response = parse(raw)
    item = parse(one(response, 1)); denom, amount = coin(one(response, 2))
    scaled_shares = unsigned(text(item, 3))
    return {'delegator': text(item, 1), 'validator': text(item, 2),
            'shares_scaled_18': str(scaled_shares), 'denom': denom, 'amount': str(amount)}


def decode_query(method, encoded):
    value = parse(base64.b64decode(encoded, validate=True))
    if method == 'Delegation':
        return {'rows': [delegation(one(value, 1))], 'next_key': ''}
    page = parse(one(value, 2, default=b''))
    key = base64.b64encode(one(page, 1, default=b'')).decode()
    rows = repeated(value, 1)
    if method == 'AllBalances':
        decoded = [{'denom': denom, 'amount': str(amount)} for denom, amount in (coin(raw) for raw in rows)]
        if len({row['denom'] for row in decoded}) != len(decoded):
            raise ValueError('Duplicate Cosmos bank balance denomination')
    elif method == 'DelegatorDelegations':
        decoded = [delegation(raw) for raw in rows]
    elif method == 'DelegatorUnbondingDelegations':
        decoded = []
        for raw in rows:
            row = parse(raw)
            entries = []
            for part in repeated(row, 3):
                entry = parse(part)
                entries.append({'creation_height': uint(entry, 1), 'initial_balance': str(unsigned(text(entry, 3))),
                                'balance': str(unsigned(text(entry, 4)))})
            decoded.append({'delegator': text(row, 1), 'validator': text(row, 2), 'entries': entries})
    else:
        raise ValueError('Unsupported selected Cosmos state query schema')
    return {'rows': decoded, 'next_key': key}
