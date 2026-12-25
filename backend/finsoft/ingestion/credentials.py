"""Provider credentials: validation and storage in the secret store. Secret values stay out of
application databases and logs."""
import json
import re

from ..security.secrets import SecretStoreError
from .domain import IngestionError

SERVICE = b'org.finsoft.local.ingestion'


def validate_secret(provider, value):
    if provider == 'blockscout_pro':
        if (not isinstance(value, dict) or set(value) != {'api_key'}
                or not isinstance(value['api_key'], str)
                or not re.fullmatch(r'proapi_[A-Za-z0-9_-]{8,256}', value['api_key'])):
            raise IngestionError('credentials_invalid', 'Blockscout Pro requires the key beginning with proapi_, without a URL. Run hidden credential setup again.')
        return value
    if provider == 'publicnode':
        if (not isinstance(value, dict) or set(value) != {'api_key'}
                or not isinstance(value['api_key'], str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{16,256}', value['api_key'])):
            raise IngestionError('credentials_invalid', 'PublicNode requires the token alone, without an endpoint URL. Run hidden credential setup again.')
        return value
    if provider in {'blockchair', 'cryptoapis', 'getblock'}:
        if (not isinstance(value, dict) or set(value) != {'api_key'}
                or not isinstance(value['api_key'], str)
                or not re.fullmatch(r'[!-~]{8,4096}', value['api_key'])):
            name = {'blockchair': 'Blockchair', 'cryptoapis': 'Crypto APIs', 'getblock': 'GetBlock'}[provider]
            raise IngestionError('credentials_invalid', f'{name} requires its API key. Run hidden credential setup again.')
        return value
    if provider != 'infura':
        raise IngestionError('credentials_invalid', 'This credential provider is not supported.')
    fields = {'api_key'}
    allowed = {'api_key', 'api_secret'}
    if not isinstance(value, dict) or not fields.issubset(value) or set(value)-allowed or any(
            not isinstance(v, str) or not 8 <= len(v) <= 4096 or '\n' in v or '\r' in v for v in value.values()):
        raise IngestionError('credentials_invalid', 'The credential fields are missing or invalid. Run local credential setup again.')
    return value


class Credentials:
    """Provider credentials (JSON values) by credential id, in the installation's secret store."""
    SERVICE = SERVICE.decode()

    def __init__(self, store):
        self.store = store

    @classmethod
    def from_config(cls, config=None):
        from ..config import load
        from ..security.secrets import open_secrets
        return cls(open_secrets(config or load()).app)

    def get(self, reference):
        try:
            value = self.store.get(self.SERVICE, reference)
        except SecretStoreError:
            value = None
        if value is None:
            raise IngestionError('credentials_unavailable', 'The stored credential is missing, locked or access was denied. Run credential setup, then resume.')
        try:
            return json.loads(value)
        except ValueError:
            raise IngestionError('credentials_invalid', 'The stored credential is invalid. Run credential setup again.') from None

    def set(self, reference, value):
        try:
            self.store.set(self.SERVICE, reference, json.dumps(value))
        except SecretStoreError as error:
            raise IngestionError('keychain_write', error.message) from None
