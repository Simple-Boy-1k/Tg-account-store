import io
import urllib.parse
import qrcode


def generate_upi_qr_bytes(
    upi_id: str,
    payee_name: str,
    amount: float | None = None,
) -> io.BytesIO:
    clean_upi = str(upi_id or "").strip()
    clean_name = str(payee_name or "").strip() or "Store"

    params = {
        "pa": clean_upi,
        "pn": clean_name,
        "cu": "INR",
    }

    if amount is not None:
        try:
            amt_val = float(amount)
            if amt_val > 0:
                params["am"] = f"{amt_val:.2f}"
        except (TypeError, ValueError):
            pass

    upi_uri = "upi://pay?" + urllib.parse.urlencode(params)
    img = qrcode.make(upi_uri)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.name = "payment_qr.png"
    buf.seek(0)
    return buf
