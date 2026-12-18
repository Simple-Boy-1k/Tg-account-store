import base64
from cryptography.fernet import Fernet
from db import get_db, list_active_accounts
from helpers import inspect_session


def run_keycheck():
    db = get_db()
    try:
        dbs = [x for x in db.client.list_database_names() if x not in ("admin", "local", "config")]
    except Exception:
        dbs = [db.name]
    cols = db.list_collection_names()
    docs = list_active_accounts()
    ok_dt, fl_dt, fl_len = [], [], []
    for d in docs:
        dt = d.get("created_at") or d.get("updated_at")
        ds = dt.strftime("%Y-%m-%d") if hasattr(dt, "strftime") else "no-date"
        if inspect_session(d)[0]:
            ok_dt.append(ds)
        else:
            fl_dt.append(ds)
            rv = d.get("encrypted_session") or ""
            rv = rv.decode("utf-8", "ignore") if isinstance(rv, (bytes, bytearray)) else str(rv)
            fl_len.append(len(rv.strip()))
    hits = []
    for dn in dbs:
        cdb = db.client[dn]
        try:
            cnames = cdb.list_collection_names()
        except Exception:
            continue
        for cn in cnames:
            try:
                for row in cdb[cn].find().limit(100):
                    if not isinstance(row, dict):
                        continue
                    for fk, fv in row.items():
                        if fk == "_id":
                            continue
                        sv = fv.decode("utf-8", "ignore").strip() if isinstance(fv, (bytes, bytearray)) else (fv.strip() if isinstance(fv, str) else "")
                        if 40 <= len(sv) <= 48 and not sv.startswith("gAAAAA"):
                            try:
                                if len(base64.urlsafe_b64decode(sv.encode())) != 32:
                                    continue
                                f = Fernet(sv.encode())
                                n = 0
                                for sd in docs:
                                    cv = sd.get("encrypted_session") or ""
                                    cv = cv.decode("utf-8", "ignore") if isinstance(cv, (bytes, bytearray)) else str(cv)
                                    cv = cv.strip()
                                    if cv.startswith("gAAAAA"):
                                        try:
                                            f.decrypt(cv.encode())
                                            n += 1
                                        except Exception:
                                            pass
                                hits.append(f"{dn}.{cn}.{fk} (_id={row.get('_id')}): unlocks={n}")
                            except Exception:
                                pass
            except Exception:
                pass
    r = lambda a: f"{min(a)}..{max(a)}" if a else "none"
    return {
        "ok": len(ok_dt), "ok_r": r(ok_dt),
        "fl": len(fl_dt), "fl_r": r(fl_dt), "fl_l": r(fl_len),
        "dbs": dbs, "cols": cols, "hits": hits[:10],
    }
