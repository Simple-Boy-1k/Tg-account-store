import base64
import hashlib
import os
import time
from cryptography.fernet import Fernet
from config import Config

_CANDS = []
_SCAN_TS = 0.0
_SCAN_TTL = 120.0
_DERIVE_HINT = ("KEY", "SECRET", "TOKEN", "HASH", "URI", "PASS", "AUTH")


def _add_key(cands: list, seen: set, src: str, raw_k, derive: bool = False):
    if isinstance(raw_k, (bytes, bytearray)):
        s = bytes(raw_k).decode("utf-8", errors="ignore").strip()
    elif isinstance(raw_k, str):
        s = raw_k.strip()
    else:
        return
    if not s or s.startswith("gAAAAA"):
        return
    if "," in s and len(s) > 48:
        for i, part in enumerate(s.split(",")):
            _add_key(cands, seen, f"{src}[{i}]", part, derive=False)
        return
    if 40 <= len(s) <= 48:
        try:
            b = s.encode("utf-8")
            if len(base64.urlsafe_b64decode(b)) == 32 and b not in seen:
                cands.append((src, Fernet(b)))
                seen.add(b)
        except Exception:
            pass
    if derive:
        try:
            dk = base64.urlsafe_b64encode(hashlib.sha256(s.encode("utf-8")).digest())
            if dk not in seen:
                cands.append((f"{src}:sha256", Fernet(dk)))
                seen.add(dk)
        except Exception:
            pass


def _scan_obj(cands: list, seen: set, prefix: str, obj, depth: int = 0):
    if depth > 2:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("_id", "encrypted_session", "enc_session", "encrypted_2fa"):
                continue
            _scan_obj(cands, seen, f"{prefix}.{k}", v, depth + 1)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:30]):
            _scan_obj(cands, seen, f"{prefix}[{i}]", v, depth + 1)
    else:
        _add_key(cands, seen, prefix, obj, derive=False)


def _refresh_candidates():
    global _CANDS, _SCAN_TS
    _SCAN_TS = time.time()
    cands, seen = [], set()
    for k, v in os.environ.items():
        ku = k.upper()
        derive = any(h in ku for h in _DERIVE_HINT)
        _add_key(cands, seen, f"env:{k}", v, derive=derive)
    for k in dir(Config):
        if k.isupper():
            v = getattr(Config, k, None)
            derive = any(h in k for h in _DERIVE_HINT)
            _add_key(cands, seen, f"cfg:{k}", v, derive=derive)
    try:
        from db import get_db
        db = get_db()
        try:
            dbs = [x for x in db.client.list_database_names() if x not in ("admin", "local", "config")]
        except Exception:
            dbs = [db.name]
        for dn in dbs:
            cdb = db.client[dn]
            try:
                cols = cdb.list_collection_names()
            except Exception:
                continue
            for cn in cols:
                if cn == "stock":
                    continue
                try:
                    for doc in cdb[cn].find().limit(500):
                        if isinstance(doc, dict):
                            _scan_obj(cands, seen, f"db:{dn}.{cn}", doc)
                except Exception:
                    pass
    except Exception:
        pass
    _CANDS = cands


def _try_cands(raw_b: bytes, default_fn, depth: int):
    for idx, (src, fer) in enumerate(_CANDS):
        try:
            dec = fer.decrypt(raw_b).decode("utf-8")
            if idx > 0:
                _CANDS.insert(0, _CANDS.pop(idx))
            if dec.startswith("gAAAAA") and depth < 1:
                inner, _ = try_decrypt_any(dec, default_fn, depth + 1)
                if inner:
                    return inner, f"ok:{src}:2x"
            return dec, f"ok:{src}"
        except Exception:
            pass
    return "", ""


def try_decrypt_any(val: str, default_fn, depth: int = 0) -> tuple[str, str]:
    clean = str(val or "").strip().strip('"').strip("'")
    if not clean:
        return "", "Empty"
    last_err = "Unknown"
    try:
        dec = default_fn(clean)
        if dec.startswith("gAAAAA") and depth < 1:
            inner, _ = try_decrypt_any(dec, default_fn, depth + 1)
            if inner:
                return inner, "ok:2x"
        return dec, "ok"
    except Exception as e:
        last_err = type(e).__name__

    raw_b = clean.encode("utf-8")
    dec, msg = _try_cands(raw_b, default_fn, depth)
    if dec:
        return dec, msg

    if (time.time() - _SCAN_TS) > _SCAN_TTL or not _CANDS:
        _refresh_candidates()
        dec, msg = _try_cands(raw_b, default_fn, depth)
        if dec:
            print(f"[KEY_RECOVERED] {msg}", flush=True)
            return dec, msg

    return "", f"DecryptFail({last_err})"
