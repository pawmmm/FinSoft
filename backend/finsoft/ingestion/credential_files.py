"""Read local credential files without copying or displaying their contents."""
import json
import os
from pathlib import Path
import stat

from .credentials import validate_secret
from .domain import IngestionError

MAX_KEY_FILE_BYTES = 32768


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def read_blockchair_key_file(path):
    message = 'Select a text file containing only the Blockchair API key, or JSON with one api_key or key field. Nothing was saved.'
    try:
        descriptor = os.open(Path(path), os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise IngestionError('credentials_invalid', message)
            payload = source.read(4097)
    except OSError:
        raise IngestionError('credential_file_unavailable', 'The selected local key file could not be read. Nothing was saved.') from None
    if len(payload) > 4096:
        raise IngestionError('credentials_invalid', message)
    try:
        value = payload.decode('utf-8-sig').strip()
        if value.startswith(('{', '"')):
            value = json.loads(value, object_pairs_hook=_unique_object)
            if isinstance(value, dict):
                if set(value) not in ({'api_key'}, {'key'}):
                    raise ValueError('Ambiguous credential fields')
                value = next(iter(value.values()))
    except (ValueError, UnicodeError):
        raise IngestionError('credentials_invalid', message) from None
    return validate_secret('blockchair', {'api_key': value})
