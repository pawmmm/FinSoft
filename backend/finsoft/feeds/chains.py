"""Decoders: the sync records of one transaction → the movements of one account's addresses.

Quantities are exact (integers scaled by the chain's decimals). A token is named by its contract
(``erc20-base:<network>:<contract>``, ``spl-base:solana:<mint>``); the engine maps it to a ledger asset.
Chains without a decoder yield one movement-less transaction with a note, so the activity is asked
about rather than missed.
"""

from datetime import datetime, timezone
from decimal import Decimal

from .model import Movement, Tx, family

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
NATIVE = {"ethereum": "ETH", "base": "ETH", "arbitrum": "ETH", "optimism": "ETH", "zksync": "ETH", "manta-pacific": "ETH",
          "linea": "ETH", "scroll": "ETH", "blast": "ETH", "polygon": "MATIC", "binance-smart-chain": "BNB", "opbnb": "BNB",
          "monad": "MON", "mantle": "MNT", "avalanche": "AVAX", "gnosis": "XDAI",
          "solana": "SOL", "bitcoin": "BTC", "litecoin": "LTC", "bitcoin_cash": "BCH", "dash": "DASH", "zcash": "ZEC",
          "digibyte": "DGB", "dogecoin": "DOGE"}
UTXO_NETWORKS = {"bitcoin", "litecoin", "bitcoin_cash", "dash", "zcash", "digibyte", "dogecoin"}
E18, E9, E8 = Decimal(10) ** 18, Decimal(10) ** 9, Decimal(10) ** 8


def iso(seconds):
    return datetime.fromtimestamp(int(seconds), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _iso_text(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _hex(value):
    return int(value, 16) if isinstance(value, str) and value.startswith("0x") else int(value or 0)


def _addr(value):
    """An address from an index record: a string, or an object with ``hash``."""
    if isinstance(value, dict):
        value = value.get("hash")
    return (value or "").lower()


def _first(records, name):
    return next((v for f, v in records if f == name), None)


# ---- EVM ------------------------------------------------------------------------------------------
def _walk_calls(frame, out, top=True):
    if not top and frame.get("value") and _hex(frame["value"]) and frame.get("type", "CALL").upper() in ("CALL", "CREATE", "CREATE2", "SELFDESTRUCT"):
        out.append((frame.get("from", "").lower(), (frame.get("to") or "").lower(), _hex(frame["value"])))
    for child in frame.get("calls") or []:
        _walk_calls(child, out, False)


def evm(records, network, mine, account_id, source_id, tx_hash):
    """``mine``: this account's addresses (lower case)."""
    native = NATIVE.get(network, network.upper())
    tx, receipt, index = _first(records, "evm_transaction"), _first(records, "evm_receipt"), _first(records, "evm_index_transaction")
    block = _first(records, "evm_transaction_block")
    moves, when, failed = [], None, False

    def flow(frm, to, amount, asset, token=None, units="whole"):
        if not amount or frm == to and frm in mine:
            return
        if frm in mine:
            moves.append(Movement(asset, -amount, "principal", to or None, token, units))
        if to in mine:
            moves.append(Movement(asset, amount, "principal", frm or None, token, units))

    if tx:
        frm, to, value = tx["from"].lower(), (tx.get("to") or "").lower(), _hex(tx.get("value"))
        if tx.get("blockTimestamp"):
            when = iso(_hex(tx["blockTimestamp"]))
        elif block and block.get("timestamp"):
            when = iso(_hex(block["timestamp"]))
    elif index:
        frm, to = _addr(index.get("from")), _addr(index.get("to"))
        value = int(index.get("value") or 0)
        when = _iso_text(index["timestamp"])
    else:
        return None                               # the transaction itself is not synced yet: wait for it
    if receipt:
        failed = receipt.get("status") == "0x0"
        fee = _hex(receipt.get("gasUsed")) * _hex(receipt.get("effectiveGasPrice") or (tx or {}).get("gasPrice"))
        fee += _hex(receipt.get("l1Fee") or 0)
    elif index:
        failed = index.get("result") not in (None, "success") or index.get("status") == "error"
        fee = int((index.get("fee") or {}).get("value") or 0)
    else:
        fee = 0
    if frm in mine and fee:
        moves.append(Movement(native, -Decimal(fee) / E18, "fee"))
    if not failed:
        flow(frm, to, Decimal(value) / E18, native)
        internal = []
        trace = _first(records, "evm_call_trace")
        if trace:
            _walk_calls(trace, internal)
        else:
            for f, v in records:
                if f == "evm_index_internal" and v.get("success", True) and int(v.get("value") or 0):
                    internal.append((_addr(v.get("from")), _addr(v.get("to")), int(v["value"])))
        for a, b, amount in internal:
            flow(a, b, Decimal(amount) / E18, native)
        logs = (receipt or {}).get("logs")
        if logs is None:
            seen, logs = set(), []
            for f, v in records:
                if f == "evm_log" and (v["logIndex"]) not in seen:
                    seen.add(v["logIndex"])
                    logs.append(v)
        if logs:
            for log in logs:
                topics = log.get("topics") or []
                if len(topics) == 3 and topics[0] == TRANSFER and log.get("data", "0x") not in ("0x", ""):
                    contract = log["address"].lower()
                    token = f"erc20-base:{network}:{contract}"
                    flow("0x" + topics[1][-40:], "0x" + topics[2][-40:], Decimal(_hex(log["data"][:66])), token, token, "base")
                elif len(topics) == 4 and topics[0] == TRANSFER:
                    contract = log["address"].lower()
                    token = f"erc721:{network}:{contract}:{_hex(topics[3])}"
                    flow("0x" + topics[1][-40:], "0x" + topics[2][-40:], Decimal(1), token, token, "whole")
        else:
            for f, v in records:
                if f == "evm_index_token" and v.get("token_type") == "ERC-20":
                    contract = _addr(v["token"].get("address_hash") or v["token"].get("address"))
                    token = f"erc20-base:{network}:{contract}"
                    flow(_addr(v.get("from")), _addr(v.get("to")), Decimal(int(v["total"]["value"])), token, token, "base")
    when = when or next((_iso_text(v["timestamp"]) for f, v in records if f.startswith("evm_index") and v.get("timestamp")), None)
    return Tx(network, tx_hash, when, account_id, source_id, _net(moves), failed)


def _net(moves):
    """Combine movements of the same asset, role and counterparty (e.g. a token in and out in one swap stays two)."""
    out = {}
    for m in moves:
        key = (m.asset, m.role, m.counterparty, m.quantity > 0)
        if key in out:
            out[key].quantity += m.quantity
        else:
            out[key] = Movement(m.asset, m.quantity, m.role, m.counterparty, m.token, m.units)
    return [m for m in out.values() if m.quantity != 0]


# ---- Solana ---------------------------------------------------------------------------------------
def solana(records, network, mine, account_id, source_id, tx_hash):
    tx = _first(records, "solana_transaction")
    if tx is None:
        return None
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]
    meta = tx["meta"]
    failed = meta.get("err") is not None
    deltas = [post - pre for pre, post in zip(meta["preBalances"], meta["postBalances"])]
    moves = []
    for i, key in enumerate(keys):
        if key not in mine:
            continue
        fee = meta.get("fee", 0) if i == 0 else 0
        principal = deltas[i] + fee
        if fee:
            moves.append(Movement("SOL", -Decimal(fee) / E9, "fee"))
        if principal and not failed:
            others = [keys[j] for j, d in enumerate(deltas) if j != i and keys[j] not in mine and d == -principal]
            moves.append(Movement("SOL", Decimal(principal) / E9, "principal", others[0] if len(others) == 1 else None))
    if not failed:
        balances = {}
        for side, rows in (("pre", meta.get("preTokenBalances") or []), ("post", meta.get("postTokenBalances") or [])):
            for row in rows:
                amount = row["uiTokenAmount"]
                key = (row.get("owner"), row["mint"])
                entry = balances.setdefault(key, {"pre": 0, "post": 0, "decimals": amount["decimals"]})
                entry[side] += int(amount["amount"])
        for (owner, mint), b in balances.items():
            change = b["post"] - b["pre"]
            if owner in mine and change:
                others = [o for (o, m), x in balances.items() if m == mint and o not in mine and x["post"] - x["pre"] == -change]
                token = f"spl-base:solana:{mint}"
                moves.append(Movement(token, Decimal(change) / Decimal(10) ** b["decimals"], "principal",
                                      others[0] if len(others) == 1 else None, token, "whole"))
    return Tx(network, tx_hash, iso(tx["blockTime"]), account_id, source_id, _net(moves), failed)


# ---- Bitcoin family ---------------------------------------------------------------------------------
def utxo(records, network, mine, account_id, source_id, tx_hash):
    tx = _first(records, "utxo_transaction")
    if tx is None:
        return None
    coin = NATIVE.get(network, network.upper())
    if "vin" in tx:                                   # Esplora format, satoshis
        inputs = [((i.get("prevout") or {}).get("scriptpubkey_address"), Decimal((i.get("prevout") or {}).get("value", 0)) / E8) for i in tx["vin"]]
        outputs = [(o.get("scriptpubkey_address"), Decimal(o["value"]) / E8) for o in tx["vout"]]
        fee = Decimal(tx.get("fee", 0)) / E8
        when = iso(tx["status"]["block_time"]) if tx.get("status", {}).get("block_time") else None
    elif "transaction" in tx:                         # Blockchair format, satoshis
        inputs = [(i.get("recipient"), Decimal(i["value"]) / E8) for i in tx["inputs"]]
        outputs = [(o.get("recipient"), Decimal(o["value"]) / E8) for o in tx["outputs"]]
        info = tx["transaction"]
        fee = Decimal(info["fee"]) / E8 if info.get("fee") is not None else sum((v for _, v in inputs), Decimal(0)) - sum((v for _, v in outputs), Decimal(0))
        when = _iso_text(info["time"].replace(" ", "T") + "Z") if info.get("time") else None
    elif isinstance(tx.get("block"), dict):           # Haskoin format, satoshis
        inputs = [(i.get("address"), Decimal(i["value"]) / E8) for i in tx["inputs"]]
        outputs = [(o.get("address"), Decimal(o["value"]) / E8) for o in tx["outputs"]]
        fee = Decimal(tx["fee"]) / E8 if tx.get("fee") is not None else sum((v for _, v in inputs), Decimal(0)) - sum((v for _, v in outputs), Decimal(0))
        when = iso(tx["time"]) if tx.get("time") else None
    else:                                             # Crypto APIs format, whole coins
        inputs = [((i.get("addresses") or [None])[0], Decimal(i["value"]["amount"])) for i in tx["inputs"]]
        outputs = [((o.get("addresses") or [None])[0], Decimal(o["value"]["amount"])) for o in tx["outputs"]]
        fee = (Decimal(tx["fee"]["amount"]) if (tx.get("fee") or {}).get("amount") is not None
               else sum((v for _, v in inputs), Decimal(0)) - sum((v for _, v in outputs), Decimal(0)))
        when = iso(tx["timestamp"]) if tx.get("timestamp") else None
    norm = lambda a: (a or "").split(":")[-1]
    mine_n = {norm(a) for a in mine}
    spent = sum((v for a, v in inputs if norm(a) in mine_n), Decimal(0))
    received = sum((v for a, v in outputs if norm(a) in mine_n), Decimal(0))
    moves = []
    if spent:
        ours_all = all(norm(a) in mine_n for a, _ in inputs)
        paid_fee = fee if ours_all else Decimal(0)
        moves.append(Movement(coin, -paid_fee, "fee"))
        out_to = [(norm(a), v) for a, v in outputs if norm(a) not in mine_n]
        for address, value in out_to:
            moves.append(Movement(coin, -value, "principal", address))
        rest = received - (spent - paid_fee - sum((v for _, v in out_to), Decimal(0)))
        if rest:                                      # inputs from others in the same transaction (joins)
            moves.append(Movement(coin, rest, "principal", None))
    elif received:
        senders = {norm(a) for a, _ in inputs if a}
        moves.append(Movement(coin, received, "principal", senders.pop() if len(senders) == 1 else None))
    return Tx(network, tx_hash, when, account_id, source_id, _net(moves))


DECODERS = {"evm": evm, "solana": solana}


def decode(records, network, mine, account_id, source_id, tx_hash):
    """The account's movements in one transaction, or a note-only transaction when no decoder applies."""
    decoder = DECODERS.get(family(network)) or (utxo if network in UTXO_NETWORKS else None)
    tx = decoder(records, network, mine, account_id, source_id, tx_hash) if decoder else None
    if tx is None or tx.occurred_at is None:
        when = None
        for _, v in records:
            for key in ("blockTime", "timestamp", "block_time"):
                if isinstance(v, dict) and v.get(key):
                    value = v[key]
                    when = iso(value) if isinstance(value, (int, float)) or str(value).isdigit() else _iso_text(str(value))
                    break
            if when:
                break
        families = sorted({f for f, _ in records})
        if tx is not None:
            return Tx(network, tx_hash, when or "", account_id, source_id, tx.movements)
        return Tx(network, tx_hash, when or "", account_id, source_id, [],
                  note=("details not synced yet (" if decoder else "no reader for this chain yet (") + ", ".join(families) + ")",
                  kind="incomplete" if decoder else "unsupported")
    return tx
