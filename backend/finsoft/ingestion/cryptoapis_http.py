"""Fixed Crypto APIs mainnet data reads and address-index registration only."""
import re

HOST = 'rest.cryptoapis.io'
API_VERSION = '2024-12-12'
CHAIN = r'(?:litecoin|bitcoin-cash|dash|zcash)'
EVM_CHAIN = r'(?:ethereum|ethereum-classic|binance-smart-chain|polygon|arbitrum|avalanche|base|optimism)'
# Supported individual address forms fit within 90 characters; serialized BIP32
# extended keys do not. An xpub pasted as an "address" must never reach the wire.
ADDRESS = r'[A-Za-z0-9:]{20,90}'


def endpoint(path, parameters, address):
    """Fixed reads and individual-address indexing; no signing or wallet writes."""
    if not isinstance(path, str) or len(path) > 400 or not isinstance(parameters, dict):
        raise ValueError('Invalid Crypto APIs query')
    manage = bool(re.fullmatch(r'/addresses-historical/manage/' + CHAIN + r'/mainnet', path))
    history = bool(re.fullmatch(r'/addresses-historical/utxo/' + CHAIN + r'/mainnet/' + ADDRESS + r'/transactions(?:/from-timestamp/0)?', path))
    stats = bool(re.fullmatch(r'/addresses-historical/utxo/' + CHAIN + r'/mainnet/' + ADDRESS + r'/statistics', path))
    balance = bool(re.fullmatch(r'/addresses-latest/utxo/' + CHAIN + r'/mainnet/' + ADDRESS + r'/balance', path))
    block = bool(re.fullmatch(r'/blocks/utxo/' + CHAIN + r'/mainnet/(?:latest|height/[0-9]{1,12})/details', path))
    internal = bool(re.fullmatch(r'/transactions/evm/' + EVM_CHAIN + r'/mainnet/0x[0-9a-f]{64}/internal', path))
    # This product lists only the provider's recent 14-day window. It must not
    # be represented as genesis history or create an address-sync subscription.
    recent_tokens = bool(re.fullmatch(r'/addresses-latest/evm/' + EVM_CHAIN
        + r'/mainnet/0x[0-9a-f]{40}/tokens-transfers', path))
    if not any((manage, history, stats, balance, block, internal, recent_tokens)):
        raise ValueError('Only supported Crypto APIs mainnet query routes are permitted')
    allowed = ({'limit', 'offset'} if internal else {'limit', 'startingAfter'} if manage
               else {'limit', 'startingAfter', 'sortingOrder'} if history or recent_tokens else set())
    if set(parameters) - allowed:
        raise ValueError('Unsupported Crypto APIs query parameters')
    if 'limit' in parameters and (type(parameters['limit']) is not int or not 1 <= parameters['limit'] <= 50):
        raise ValueError('Crypto APIs page size must be between 1 and 50')
    if 'startingAfter' in parameters:
        cursor = parameters['startingAfter']
        # EVM latest pages return padded base64 cursors. Keep the existing
        # UTXO cursor contract; pass opaque EVM cursors as encoded query values.
        pattern = r'[A-Za-z0-9_+/-]{1,254}={0,2}' if recent_tokens else r'[A-Za-z0-9_-]{1,128}'
        if (not isinstance(cursor, str) or len(cursor) > (256 if recent_tokens else 128)
                or not re.fullmatch(pattern, cursor)):
            raise ValueError('Invalid Crypto APIs page cursor')
    if 'offset' in parameters and (type(parameters['offset']) is not int or not 0 <= parameters['offset'] <= 100000):
        raise ValueError('Invalid Crypto APIs page offset')
    if 'sortingOrder' in parameters and parameters['sortingOrder'] != 'ascending':
        raise ValueError('Crypto APIs history must be read in ascending order')
    if address is not None:
        if not manage or parameters or not isinstance(address, str) or not re.fullmatch(ADDRESS, address):
            raise ValueError('Only a single public address may be registered for history indexing')
        return 'https://' + HOST + path, 'POST', {'data': {'item': {'address': address}}}
    return 'https://' + HOST + path, 'GET', None
