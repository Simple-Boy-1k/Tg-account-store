def list_user_wallet_activity(user_id: int, limit: int = 10) -> list[dict]:
    """User ki recent Purchase aur Deposit activity return karta hai."""
    events = []
    try:
        db = get_db()
        for doc in db["wallet_activity"].find({"user_id": int(user_id)}).sort("_id", -1).limit(int(limit)):
            events.append(
                {
                    "type": str(doc.get("type") or "Activity"),
                    "delta": float(doc.get("delta", 0.0)),
                    "after": float(doc.get("after", 0.0)),
                }
            )
    except Exception:
        pass

    if events:
        return events[:limit]

    # Fallback: orders se purchase entries banao agar alag collection nahi hai
    try:
        orders = list_user_orders(int(user_id))
        running_bal = float((get_or_create_user(int(user_id)) or {}).get("balance", 0.0))
        for o in orders[:limit]:
            amt = float(o.get("price", 0.0))
            events.append(
                {
                    "type": "Purchase",
                    "delta": -abs(amt),
                    "after": running_bal,
                }
            )
    except Exception:
        pass
    return events[:limit]


def record_wallet_activity(user_id: int, act_type: str, delta: float):
    """Balance change hone par activity record karta hai."""
    try:
        db = get_db()
        u = get_or_create_user(int(user_id)) or {}
        after_bal = float(u.get("balance", 0.0))
        db["wallet_activity"].insert_one(
            {
                "user_id": int(user_id),
                "type": str(act_type),
                "delta": float(delta),
                "after": after_bal,
            }
        )
    except Exception:
        pass
