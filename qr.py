import io
import urllib.parse
import qrcode


def generate_upi_qr_bytes(upi_id: str, payee_name: str, amount: float | None = None) -> io.BytesIO:
    params = {
        "pa": upi_id.strip(),
        "pn": payee_name.strip() or "Store",
        "cu": "INR",
    }
    if amount is not None and float(amount) > 0:
        params["am"] = f"{float(amount):.2f}"

    upi_uri = "upi://pay?" + urllib.parse.urlencode(params)
    img = qrcode.make(upi_uri)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.name = "payment_qr.png"
    buf.seek(0)
    return buf
