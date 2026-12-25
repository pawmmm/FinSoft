"""Known Bitcoin transaction proofs without assigning counterpart ownership.

Check serialized txids, every prevout's serialized amount/script, a Merkle path,
and the containing 80-byte header at the index's confirmed height. This is not a
local full node: chain work, consensus and witness commitments are not verified.
Public API contract: Blockstream/esplora API.md, GET-only transaction/block reads.
"""
import hashlib
from io import BytesIO
import re

from embit.transaction import Transaction

from .domain import IngestionError, Page, Record

GENESIS = '000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f'
HASH = re.compile(r'[0-9a-f]{64}')
MAX_MONEY = 21_000_000 * 100_000_000


def reject(code, message):
    raise IngestionError(code, message)


def sha256d(value):
    return hashlib.sha256(hashlib.sha256(value).digest()).digest()


def raw_transaction(raw, expected):
    if (not isinstance(raw, str) or not re.fullmatch(r'(?:[0-9a-f]{2}){10,4000000}', raw)
            or not isinstance(expected, str) or not HASH.fullmatch(expected)):
        reject('bitcoin_raw_identity', 'A raw Bitcoin transaction has invalid encoding or identity.')
    try:
        body = bytes.fromhex(raw); stream = BytesIO(body)
        value = Transaction.read_from(stream)
        if stream.read() or value.serialize() != body or value.txid().hex() != expected:
            raise ValueError
        if not value.vin or not value.vout or any(not 0 <= output.value <= MAX_MONEY for output in value.vout):
            raise ValueError
        if sum(output.value for output in value.vout) > MAX_MONEY:
            raise ValueError
    except Exception:
        reject('bitcoin_raw_identity', 'A serialized Bitcoin transaction does not match its requested txid.')
    return value


def output_matches(indexed, output):
    if (not isinstance(indexed, dict) or type(indexed.get('value')) is not int
            or indexed['value'] != output.value or indexed.get('scriptpubkey') != output.script_pubkey.data.hex()):
        reject('bitcoin_output_mismatch', 'An indexed Bitcoin output differs from its serialized value or script.')
    try:
        derived = output.script_pubkey.address()
    except ValueError:
        derived = None
    if indexed.get('scriptpubkey_address') != derived:
        reject('bitcoin_output_address', 'A Bitcoin output address does not match its serialized mainnet script.')


def verify_envelope(value, tx_hash, parsed, header_hex, merkle, block_hash, cutoff):
    if (not isinstance(value, dict) or value.get('txid') != tx_hash
            or type(value.get('version')) is not int or value['version'] != parsed.version
            or type(value.get('locktime')) is not int or value['locktime'] != parsed.locktime
            or not isinstance(value.get('vin'), list) or len(value['vin']) != len(parsed.vin)
            or not isinstance(value.get('vout'), list) or len(value['vout']) != len(parsed.vout)):
        reject('bitcoin_transaction_identity', 'The indexed and serialized Bitcoin transaction identities do not agree.')
    state = value.get('status')
    if (not isinstance(state, dict) or state.get('confirmed') is not True
            or type(state.get('block_height')) is not int or not 0 <= state['block_height'] <= cutoff
            or not isinstance(block_hash, str) or not HASH.fullmatch(block_hash)
            or state.get('block_hash') != block_hash):
        reject('bitcoin_block_identity', 'The Bitcoin transaction is not confirmed in its requested indexed block range.')
    if not isinstance(header_hex, str) or not re.fullmatch(r'[0-9a-f]{160}', header_hex):
        reject('bitcoin_block_header', 'A Bitcoin containing header must have exactly 80 bytes.')
    header = bytes.fromhex(header_hex)
    if (sha256d(header)[::-1].hex() != block_hash
            or type(state.get('block_time')) is not int or int.from_bytes(header[68:72], 'little') != state['block_time']):
        reject('bitcoin_block_header', 'The Bitcoin containing header does not match its block hash or time.')
    if (not isinstance(merkle, dict) or type(merkle.get('block_height')) is not int
            or merkle['block_height'] != state['block_height'] or type(merkle.get('pos')) is not int
            or not isinstance(merkle.get('merkle'), list) or len(merkle['merkle']) > 32
            or not 0 <= merkle['pos'] < 2**len(merkle['merkle'])
            or any(not isinstance(sibling, str) or not HASH.fullmatch(sibling) for sibling in merkle['merkle'])):
        reject('bitcoin_merkle_proof', 'The Bitcoin transaction has an invalid Merkle path or block height.')
    node, position = bytes.fromhex(tx_hash)[::-1], merkle['pos']
    for sibling in merkle['merkle']:
        sibling = bytes.fromhex(sibling)[::-1]
        node = sha256d(sibling + node if position & 1 else node + sibling); position >>= 1
    if node != header[36:68]:
        reject('bitcoin_merkle_proof', 'The Bitcoin transaction Merkle path does not match its containing header.')
    for indexed, output in zip(value['vout'], parsed.vout):
        output_matches(indexed, output)


def input_parents(value, parsed):
    parents = set()
    for indexed, entry in zip(value['vin'], parsed.vin):
        coinbase = entry.txid == bytes(32) and entry.vout == 0xffffffff
        if (not isinstance(indexed, dict) or indexed.get('txid') != entry.txid.hex()
                or type(indexed.get('vout')) is not int or indexed['vout'] != entry.vout
                or indexed.get('is_coinbase') is not coinbase):
            reject('bitcoin_input_identity', 'An indexed Bitcoin input does not match its serialized outpoint.')
        if coinbase:
            if len(parsed.vin) != 1 or indexed.get('prevout') is not None:
                reject('bitcoin_input_identity', 'The indexed Bitcoin coinbase input is invalid.')
        else:
            parents.add(entry.txid.hex())
    if len(parents) > 100:
        reject('bitcoin_proof_input_limit', 'This transaction needs more than 100 previous transactions. Review a separately budgeted proof batch.')
    return parents


def verify_inputs_and_fee(value, parsed, parents):
    total = 0; coinbase = False
    for indexed, entry in zip(value['vin'], parsed.vin):
        if indexed['is_coinbase']:
            coinbase = True; continue
        parent = parents[entry.txid.hex()]
        if entry.vout >= len(parent.vout):
            reject('bitcoin_input_outpoint', 'A Bitcoin input references an output absent from its serialized previous transaction.')
        previous = parent.vout[entry.vout]
        output_matches(indexed.get('prevout'), previous); total += previous.value
    fee = 0 if coinbase else total - sum(output.value for output in parsed.vout)
    if type(value.get('fee')) is not int or not 0 <= fee <= MAX_MONEY or value['fee'] != fee:
        reject('bitcoin_fee_mismatch', 'The indexed Bitcoin fee does not match its serialized inputs and outputs.')


def transaction_page(source, job, stream, transport, hashes):
    anchor = job['plan']['anchor']; records = []; after = stream['cursor'].get('after', '')
    for tx_hash in hashes:
        value, indexed_fetch = transport.public('esplora', '/tx/' + tx_hash)
        raw, raw_fetch = transport.public('esplora', '/tx/' + tx_hash + '/hex')
        parsed = raw_transaction(raw, tx_hash)
        merkle, merkle_fetch = transport.public('esplora', '/tx/' + tx_hash + '/merkle-proof')
        height = (value.get('status') or {}).get('block_height') if isinstance(value, dict) else None
        if type(height) is not int or not 0 <= height <= anchor['block_number']:
            reject('bitcoin_block_identity', 'A referenced Bitcoin transaction is outside the confirmed range.')
        block_hash, _ = transport.public('esplora', '/block-height/' + str(height))
        if not isinstance(block_hash, str) or not HASH.fullmatch(block_hash):
            reject('bitcoin_block_identity', 'The Bitcoin index omitted a canonical block hash.')
        header, header_fetch = transport.public('esplora', '/block/' + block_hash + '/header')
        verify_envelope(value, tx_hash, parsed, header, merkle, block_hash, anchor['block_number'])
        parents = {}
        for parent_hash in sorted(input_parents(value, parsed)):
            parent_raw, fetch = transport.public('esplora', '/tx/' + parent_hash + '/hex')
            parents[parent_hash] = raw_transaction(parent_raw, parent_hash)
            records.append(Record('bitcoin_prevout_raw', parent_hash, {'txid': parent_hash, 'hex': parent_raw}, fetch, parent_hash))
        verify_inputs_and_fee(value, parsed, parents)
        records.extend([
            Record('bitcoin_transaction_raw', tx_hash, {'txid': tx_hash, 'hex': raw}, raw_fetch, tx_hash, height),
            Record('bitcoin_merkle_proof', tx_hash, merkle, merkle_fetch, tx_hash, height),
            Record('bitcoin_block_header', block_hash, {'block_hash': block_hash, 'height': height, 'hex': header}, header_fetch, tx_hash, height),
            Record('bitcoin_transaction_proof', tx_hash, {
                'txid': tx_hash, 'block_hash': block_hash, 'height': height,
                'serialized_txid_verified': True, 'serialized_prevouts_verified': True,
                'merkle_inclusion_verified': True, 'header_hash_and_time_verified': True,
                'mainnet_genesis_verified': True, 'chain_height_authority': 'esplora',
                'full_header_chain_and_consensus_verified': False,
                'scope': 'known_exchange_funding_transaction_only'}, header_fetch, tx_hash, height),
            Record('utxo_transaction', tx_hash, value, indexed_fetch, tx_hash, height),
        ])
        after = tx_hash
    current_hash, _ = transport.public('esplora', '/block-height/' + str(anchor['block_number']))
    if current_hash != anchor['block_hash']:
        reject('reorg', 'The pinned Bitcoin block changed. Cancel this proof job and review a new batch.')
    return Page(records, {'after': after}, not hashes, 'verified_known_bitcoin_transaction_set_only', False)
