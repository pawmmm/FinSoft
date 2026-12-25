"""Plaid API client. Keys (client id and secret) and each item's access token come from the secret store
and are sent only to Plaid's own hosts; errors carry Plaid's error code and message, never a key."""

import json
import urllib.error
import urllib.request

HOSTS = {"sandbox": "https://sandbox.plaid.com", "production": "https://production.plaid.com"}
SERVICE = "org.finsoft.server"
KEYS = "plaid.keys"                       # {"client_id", "secret", "environment"}


def token_name(item_id):
    return f"plaid.item.{item_id}"


class PlaidError(RuntimeError):
    def __init__(self, code, message, status=None, kind=None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status, self.kind = code, message, status, kind


def urllib_transport(url, body, timeout=60):
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Plaid-Version": "2020-09-14"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}


class Plaid:
    """``keys``: {"client_id", "secret", "environment"}; ``transport(url, body) -> (status, json)``."""

    def __init__(self, keys, transport=None):
        if not keys or not keys.get("client_id") or not keys.get("secret"):
            raise PlaidError("NOT_CONFIGURED", "Enter your Plaid client id and secret first")
        if keys.get("environment") not in HOSTS:
            raise PlaidError("NOT_CONFIGURED", "Choose Plaid's environment: sandbox or production")
        self.keys, self.transport = keys, transport or urllib_transport
        self.environment = keys["environment"]

    def call(self, path, body):
        status, data = self.transport(HOSTS[self.environment] + path,
                                      {"client_id": self.keys["client_id"], "secret": self.keys["secret"], **body})
        if status != 200 or (isinstance(data, dict) and data.get("error_code")):
            data = data if isinstance(data, dict) else {}
            raise PlaidError(data.get("error_code") or f"HTTP_{status}",
                             data.get("display_message") or data.get("error_message") or "Plaid refused the request",
                             status, data.get("error_type"))
        return data

    # ---- Link ------------------------------------------------------------------------------------
    def link_token(self, user_id, access_token=None, days=730, product="transactions"):
        """``product``: "transactions" (bank and card accounts with their history), "liabilities" (mortgages
        and student loans: the lender's balance, rate, escrow and payments — lenders give no history) or
        "investments" (brokerage and retirement accounts: holdings, securities and investment transactions)."""
        body = {"client_name": "FinSoft", "language": "en", "country_codes": ["US"], "user": {"client_user_id": user_id}}
        if access_token:                  # update mode: sign in again to an item
            body["access_token"] = access_token
        elif product == "liabilities":
            body.update(products=["liabilities"], account_filters={"loan": {"account_subtypes": ["mortgage", "student"]}})
        elif product == "investments":
            body.update(products=["investments"], account_filters={"investment": {"account_subtypes": ["all"]}})
        else:
            body.update(products=["transactions"], transactions={"days_requested": days},
                        account_filters={"depository": {"account_subtypes": ["all"]}, "credit": {"account_subtypes": ["all"]}})
        return self.call("/link/token/create", body)["link_token"]

    def exchange(self, public_token):
        data = self.call("/item/public_token/exchange", {"public_token": public_token})
        return data["item_id"], data["access_token"]

    # ---- items -----------------------------------------------------------------------------------
    def accounts(self, access_token):
        return self.call("/accounts/get", {"access_token": access_token})

    def sync(self, access_token, cursor=None, count=500):
        body = {"access_token": access_token, "count": count, "options": {"include_original_description": True}}
        if cursor:
            body["cursor"] = cursor
        return self.call("/transactions/sync", body)

    def liabilities(self, access_token):
        """{"accounts": [...], "liabilities": {"mortgage": [...], "student": [...], "credit": [...]}}"""
        return self.call("/liabilities/get", {"access_token": access_token})

    def holdings(self, access_token):
        """{"accounts": [...], "holdings": [...], "securities": [...]}"""
        return self.call("/investments/holdings/get", {"access_token": access_token})

    def investment_transactions(self, access_token, start, end):
        """Every investment transaction from ``start`` to ``end`` (ISO dates), all pages:
        {"accounts", "investment_transactions", "securities"}."""
        out = {"accounts": [], "investment_transactions": [], "securities": []}
        offset = 0
        while True:
            page = self.call("/investments/transactions/get", {"access_token": access_token, "start_date": start, "end_date": end,
                                                               "options": {"count": 500, "offset": offset}})
            for key in out:
                out[key] += page.get(key) or []
            got = len(page.get("investment_transactions") or [])
            offset += got
            if not got or offset >= (page.get("total_investment_transactions") or 0):
                return out

    def item(self, access_token):
        """{"item": {...}, "status": {"transactions": {"last_successful_update", "last_failed_update"},
        "investments": {...}, "last_webhook": ...}}: when Plaid last fetched from the institution."""
        return self.call("/item/get", {"access_token": access_token})

    def remove(self, access_token):
        return self.call("/item/remove", {"access_token": access_token})

    def sandbox_public_token(self, institution_id="ins_109508", product="transactions"):
        """Sandbox only: an item without Link (tests and trying FinSoft with Plaid's test bank)."""
        return self.call("/sandbox/public_token/create", {"institution_id": institution_id,
                                                          "initial_products": [product]})["public_token"]
