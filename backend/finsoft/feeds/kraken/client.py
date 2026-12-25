"""Kraken's private REST API (read-only use: Balance, Ledgers). Requests are signed with the key's secret
(HMAC-SHA512 of the path and SHA-256 of nonce + body); the key and secret go only to api.kraken.com and are
never logged. Nonces always increase (the caller keeps the last one)."""

import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

HOST = "https://api.kraken.com"
# Kraken's asset codes → the ledger's coins (a code with a suffix — .S staked, .B bonded, .F/.M/.P earn — is the same coin)
CODES = {"XXBT": "BTC", "XBT": "BTC", "XXBT.M": "BTC", "XETH": "ETH", "ETH2": "ETH", "ETH2.S": "ETH", "ZUSD": "USD", "USD.HOLD": "USD",
         "USD.M": "USD", "XXDG": "DOGE", "XDG": "DOGE", "XXRP": "XRP", "XLTC": "LTC", "XXLM": "XLM", "XZEC": "ZEC", "XXMR": "XMR",
         "XETC": "ETC", "XREP": "REP", "XMLN": "MLN", "XXTZ": "XTZ", "ZEUR": "EUR", "ZGBP": "GBP", "ZCAD": "CAD", "ZJPY": "JPY"}


def coin(code):
    """The ledger's coin for a Kraken asset code."""
    if code in CODES:
        return CODES[code]
    base = code.split(".")[0]
    return CODES.get(base, base)


class KrakenError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def urllib_transport(url, body, headers, timeout=60):
    request = urllib.request.Request(url, data=body.encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}


class Kraken:
    """``key``: {"api_key", "api_secret"}; ``transport(url, body, headers) -> (status, json)``; ``last_nonce``: the
    highest nonce used with this key so far (``self.nonce`` is the last one this client used)."""

    def __init__(self, key, transport=None, last_nonce=0):
        if not key or not key.get("api_key") or not key.get("api_secret"):
            raise KrakenError("NO_KEY", "The API key and secret are missing")
        self.key, self.transport, self.nonce = key, transport or urllib_transport, int(last_nonce or 0)

    def private(self, method, data=None):
        path = f"/0/private/{method}"
        self.nonce = max(self.nonce + 1, time.time_ns() // 1000)
        body = urllib.parse.urlencode({"nonce": self.nonce, **(data or {})})
        try:
            secret = base64.b64decode(self.key["api_secret"])
        except (ValueError, TypeError):
            raise KrakenError("BAD_SECRET", "The API secret is not valid") from None
        digest = hashlib.sha256((str(self.nonce) + body).encode()).digest()
        signature = base64.b64encode(hmac.new(secret, path.encode() + digest, hashlib.sha512).digest()).decode()
        status, data = self.transport(HOST + path, body, {"API-Key": self.key["api_key"], "API-Sign": signature,
                                                          "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
        errors = (data or {}).get("error") or ([] if status == 200 else [f"EGeneral:HTTP {status}"])
        if errors:
            code, _, message = str(errors[0]).partition(":")
            raise KrakenError(code or "EGeneral", message or str(errors[0]))
        return data.get("result") or {}

    def balance(self):
        return self.private("Balance")

    def ledgers(self, start=None):
        """Every ledger entry since ``start`` (unix seconds), all pages: {ledger id: entry}."""
        out, offset = {}, 0
        while True:
            page = self.private("Ledgers", {"ofs": offset, **({"start": int(start)} if start else {})})
            rows = page.get("ledger") or {}
            out.update(rows)
            offset += len(rows)
            if not rows or offset >= int(page.get("count") or 0):
                return out
