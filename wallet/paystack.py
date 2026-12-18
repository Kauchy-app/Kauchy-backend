import hashlib
import hmac

import requests
from django.conf import settings

PAYSTACK_BASE_URL = "https://api.paystack.co"


class PaystackError(Exception):
    def __init__(self, message, payload=None):
        self.message = message
        self.payload = payload or {}
        super().__init__(message)


def _headers():
    secret_key = getattr(settings, "PAYSTACK_SECRET_KEY", None)
    if not secret_key:
        raise PaystackError("Paystack is not configured.")
    return {
        "Authorization": f"Bearer {secret_key}",
        "Content-Type": "application/json",
    }


def _request(method, path, **kwargs):
    url = f"{PAYSTACK_BASE_URL}{path}"
    try:
        response = requests.request(
            method,
            url,
            headers=_headers(),
            timeout=30,
            **kwargs,
        )
    except requests.RequestException:
        raise PaystackError("Could not reach Paystack. Please try again.")

    try:
        payload = response.json()
    except ValueError:
        raise PaystackError(
            "Unexpected response from Paystack.",
            {"status_code": response.status_code},
        )

    if not isinstance(payload, dict):
        raise PaystackError("Unexpected response from Paystack.")

    payload["_status_code"] = response.status_code

    if not payload.get("status"):
        raise PaystackError(
            payload.get("message") or "Paystack request failed.",
            payload,
        )

    return payload


def list_banks(currency="NGN"):
    payload = _request("GET", "/bank", params={"currency": currency})
    return payload.get("data", []) or []


def resolve_account(account_number, bank_code):
    payload = _request(
        "GET",
        "/bank/resolve",
        params={"account_number": account_number, "bank_code": bank_code},
    )
    return payload.get("data", {}) or {}


def create_transfer_recipient(name, account_number, bank_code):
    payload = _request(
        "POST",
        "/transferrecipient",
        json={
            "type": "nuban",
            "name": name,
            "account_number": account_number,
            "bank_code": bank_code,
            "currency": "NGN",
        },
    )
    return payload.get("data", {}) or {}


def initiate_transfer(amount_kobo, recipient_code, reference, reason="Wallet withdrawal"):
    payload = _request(
        "POST",
        "/transfer",
        json={
            "source": "balance",
            "amount": int(amount_kobo),
            "recipient": recipient_code,
            "reference": reference,
            "reason": reason,
        },
    )
    return payload.get("data", {}) or {}


def finalize_transfer(transfer_code, otp):
    payload = _request(
        "POST",
        "/transfer/finalize_transfer",
        json={"transfer_code": transfer_code, "otp": otp},
    )
    return payload.get("data", {}) or {}


def verify_transfer(reference):
    payload = _request("GET", f"/transfer/verify/{reference}")
    return payload.get("data", {}) or {}


def verify_webhook_signature(raw_body, signature):
    secret_key = getattr(settings, "PAYSTACK_SECRET_KEY", None)
    if not secret_key or not signature or not raw_body:
        return False
    expected = hmac.new(
        secret_key.encode("utf-8"),
        raw_body,
        hashlib.sha512,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)
