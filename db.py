def list_available_stock(limit: int = 30):
    stock = get_db()["stock"]
    return list(stock.find({"status": "available"}).sort("created_at", -1).limit(limit))


def set_stock_item_price(stock_id: str, new_price: float) -> bool:
    stock = get_db()["stock"]
    try:
        res = stock.update_one(
            {"_id": ObjectId(stock_id)},
            {"$set": {"price": float(new_price)}},
        )
        return res.modified_count == 1 or res.matched_count == 1
    except Exception:
        return False


def claim_specific_account(stock_id: str, buyer_id: int):
    stock = get_db()["stock"]
    try:
        return stock.find_one_and_update(
            {"_id": ObjectId(stock_id), "status": "available"},
            {
                "$set": {
                    "status": "sold",
                    "buyer_id": buyer_id,
                    "sold_at": datetime.now(timezone.utc),
                }
            },
            return_document=True,
        )
    except Exception:
        return None
