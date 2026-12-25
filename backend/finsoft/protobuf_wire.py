"""Bounded protobuf wire reads for exact, explicitly selected public chain data.

This does not infer schemas. Callers select field numbers and wire types from
the relevant versioned protocol definitions. Duplicate singular fields fail.
"""

MAX_BYTES = 16 * 1024 * 1024
MAX_FIELDS = 10000


def parse(data):
    if not isinstance(data, bytes) or len(data) > MAX_BYTES:
        raise ValueError('Expected bounded protobuf bytes')
    result, offset, count = {}, 0, 0

    def varint():
        nonlocal offset
        value = 0
        for shift in range(0, 70, 7):
            if offset >= len(data):
                raise ValueError('Truncated protobuf varint')
            byte = data[offset]
            offset += 1
            if shift == 63 and byte > 1:
                raise ValueError('Protobuf varint exceeds uint64')
            value |= (byte & 127) << shift
            if not byte & 128:
                return value
        raise ValueError('Unterminated protobuf varint')

    while offset < len(data):
        key = varint()
        field, wire = key >> 3, key & 7
        if not 1 <= field < 2**29:
            raise ValueError('Invalid protobuf field number')
        count += 1
        if count > MAX_FIELDS:
            raise ValueError('Protobuf message exceeds field bound')
        if wire == 0:
            value = varint()
        elif wire in (1, 2, 5):
            length = varint() if wire == 2 else 8 if wire == 1 else 4
            if length > len(data) - offset:
                raise ValueError('Truncated protobuf field')
            value = data[offset:offset + length]
            offset += length
        else:
            raise ValueError('Unsupported protobuf wire type')
        result.setdefault(field, []).append((wire, value))
    return result


def repeated(fields, number, wire=2):
    values = fields.get(number, [])
    if any(found != wire for found, _ in values):
        raise ValueError('Unexpected protobuf field wire type')
    return [value for _, value in values]


def one(fields, number, wire=2, default=None):
    values = repeated(fields, number, wire)
    if len(values) > 1:
        raise ValueError('Duplicate singular protobuf field')
    return values[0] if values else default


def text(fields, number, default=None):
    value = one(fields, number)
    return value.decode('utf-8') if value is not None else default


def uint(fields, number, default=0):
    return one(fields, number, 0, default)


def encode_varint(value):
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError('Expected an unsigned uint64')
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def encode_bytes(number, value):
    if type(number) is not int or not 1 <= number < 2**29 or not isinstance(value, bytes) or len(value) > MAX_BYTES:
        raise ValueError('Expected a valid bounded protobuf field')
    return encode_varint(number * 8 + 2) + encode_varint(len(value)) + value


def encode_text(number, value):
    if not isinstance(value, str):
        raise ValueError('Expected UTF-8 text')
    return encode_bytes(number, value.encode('utf-8'))


def encode_uint(number, value):
    if type(number) is not int or not 1 <= number < 2**29:
        raise ValueError('Invalid protobuf field number')
    return encode_varint(number * 8) + encode_varint(value)
