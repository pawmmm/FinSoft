"""Independent byte fixtures and failures for protobuf financial observations."""
import pytest

from finsoft.protobuf_wire import encode_bytes, encode_text, encode_uint, one, parse, repeated, text, uint


def test_known_wire_bytes_and_full_width_integer_strings_keep_exact_values():
    assert text(parse(b'\x0a\x05uatom'), 1) == 'uatom'
    amount = str(2**256 - 1)
    coin = b'\x0a\x05uatom' + encode_text(2, amount)
    assert text(parse(coin), 2) == amount
    assert uint(parse(b'\x08' + b'\xff' * 9 + b'\x01'), 1) == 2**64 - 1


def test_nested_messages_and_optional_fields_remain_distinct_from_missing_amounts():
    message = encode_bytes(1, encode_text(1, 'uatom') + encode_text(2, '0')) + encode_uint(2, 100)
    fields = parse(message)
    assert text(parse(one(fields, 1)), 2) == '0'
    assert uint(fields, 2) == 100 and text(fields, 3) is None
    assert one(parse(b''), 1) is None


def test_repetition_is_explicit_and_singular_duplicates_or_wrong_types_fail():
    fields = parse(encode_text(1, 'a') + encode_text(1, 'b'))
    assert repeated(fields, 1) == [b'a', b'b']
    with pytest.raises(ValueError, match='Duplicate'): one(fields, 1)
    with pytest.raises(ValueError, match='wire type'): text(parse(encode_uint(1, 1)), 1)


@pytest.mark.parametrize('body', [b'\x00', b'\x08\x80', b'\x0a\x05abc', b'\x09abc', b'\x0dabc',
    b'\x0b', b'\x08' + b'\x80' * 10, b'\x08' + b'\xff' * 9 + b'\x02'])
def test_invalid_truncated_or_unbounded_bytes_are_never_decoded_as_zero(body):
    with pytest.raises(ValueError): parse(body)


def test_future_fixed_width_fields_are_retained_without_guessing_a_numeric_schema():
    fields = parse(b'\x09abcdefgh\x15abcd')
    assert one(fields, 1, 1) == b'abcdefgh' and one(fields, 2, 5) == b'abcd'


def test_invalid_utf8_is_not_silently_replaced():
    with pytest.raises(UnicodeError): text(parse(b'\x0a\x01\xff'), 1)


def test_field_and_input_bounds_are_enforced():
    with pytest.raises(ValueError, match='field bound'): parse(b'\x08\x00' * 10001)
    with pytest.raises(ValueError): parse(bytearray(b'\x08\x01'))
    with pytest.raises(ValueError): encode_uint(1, True)
    with pytest.raises(ValueError): encode_uint(1, 2**64)
    with pytest.raises(ValueError): encode_bytes(0, b'')
