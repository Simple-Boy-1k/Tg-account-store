import json
import time
import urllib.parse
import urllib.request
from config import Config
from qr import generate_upi_qr_bytes

CREDITED_REFS = set()


def _auth_headers(extra: dict | None = None) -> dict:
    headers = {
        "Accept": "application/json",
        "User-Agent": "PaymentModule/1.0",
    }
    api_key = str(getattr(Config, "FAM_API_KEY", "") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
        headers["X-API-Key"] = api_key
    if extra:
        headers.update(extra)
    return headers


def create_qr_order(user_id: int, amount: float):
    fallback_order_id = f"ORD{user_id}{int(time.time())}"
    gateway_url = (
        getattr(Config, "QR_GATEWAY_URL", "")
        or getattr(Config, "PAYMENT_QR_URL", "")
        or ""
    ).strip()

    if gateway_url:
        try:
            params = {
                "upi": str(getattr(Config, "UPI_ID", "")),
                "amount": f"{float(amount):.2f}",
                "user_id": str(user_id),
            }
            api_key = str(getattr(Config, "FAM_API_KEY", "") or "").strip()
            if api_key:
                params["api_key"] = api_key

            q = urllib.parse.urlencode(params)
            sep = "&" if "?" in gateway_url else "?"
            req = urllib.request.Request(
                f"{gateway_url}{sep}{q}",
                headers=_auth_headers(),
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw_text = resp.read().decode("utf-8", errors="ignore").strip()
                if 200 <= resp.status < 300:
                    data = json.loads(raw_text)
                    payload = data.get("data") if isinstance(data.get("data"), dict) else data
                    oid = str(
                        payload.get("order_id")
                        or payload.get("orderid")
                        or payload.get("client_txn_id")
                        or fallback_order_id
                    ).strip()
                    qr_url = str(payload.get("qr_url") or payload.get("qrurl") or "").strip()
                    if qr_url:
                        return oid, qr_url
        except Exception:
            pass

    qr_bytes = generate_upi_qr_bytes(Config.UPI_ID, Config.STORE_NAME, float(amount))
    return fallback_order_id, qr_bytes


def verify_payment_status(user_id: int, amount: float, order_id: str = "", utr: str = "") -> tuple[bool, str]:
    endpoint = (
        getattr(Config, "PAYMENT_VERIFY_URL", "")
        or getattr(Config, "FAM_VERIFY_URL", "")
        or ""
    ).strip()
    if not endpoint:
        return False, "Gateway verify URL configured nahi hai."

    try:
        params = {
            "user_id": str(user_id),
            "amount": f"{float(amount):.2f}",
            "upi_id": str(getattr(Config, "UPI_ID", "")),
            "order_id": str(order_id or ""),
            "utr": str(utr or ""),
        }
        api_key = str(getattr(Config, "FAM_API_KEY", "") or "").strip()
        if api_key:
            params["api_key"] = api_key

        q = urllib.parse.urlencode(params)
        sep = "&" if "?" in endpoint else "?"
        req = urllib.request.Request(
            f"{endpoint}{sep}{q}",
            headers=_auth_headers(),
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw_resp = resp.read().decode("utf-8", errors="ignore").strip()
            if resp.status < 200 or resp.status >= 300:
                return False, "Gateway response error."
            data = json.loads(raw_resp)
            if isinstance(data.get("data"), dict):
                data = {**data.get("data"), **data}

            status_str = str(data.get("status") or "").strip().lower()
            paid = bool(
                data.get("paid")
                or data.get("verified")
                or data.get("success") is True
                or status_str in ("paid", "success", "completed")
            )
            matched_ref = str(data.get("utr") or data.get("order_id") or utr or order_id or "").strip()
            if paid:
                return True, matched_ref
            return False, str(data.get("message") or "Payment abhi verify nahi hua hai.")
    except Exception as e:
        return False, f"Verify error: {e}"


def credit_once(ref_key: str, add_balance_fn, user_id: int, amount: float) -> bool:
    key = str(ref_key or "").strip()
    if key and key in CREDITED_REFS:
        return False
    if key:
        CREDITED_REFS.add(key)
    add_balance_fn(int(user_id), float(amount))
    return True
