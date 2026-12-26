from .meta import CURRENCIES


def iso(d):
    return d.isoformat() + "Z" if d else None


def user(u):
    return {"id": u.id, "email": u.email, "name": u.name}


def shop(s):
    cur = next((c for c in CURRENCIES if c["code"] == s.currency), CURRENCIES[0])
    return {
        "merchantId": s.merchant_id, "shopName": s.shop_name, "storeType": s.store_type,
        "currency": s.currency, "currencySymbol": cur["symbol"], "currencyDecimals": cur["decimals"],
        "phone": s.phone, "whatsapp": s.whatsapp, "address": s.address, "tagline": s.tagline,
    }


def product(p):
    return {
        "id": p.id, "name": p.name, "price": p.price, "description": p.description, "imageUrl": p.image_url,
        "category": p.category, "attr1": p.attr1, "attr2": p.attr2, "storeType": p.store_type,
        "stock": p.stock, "active": p.active, "createdAt": iso(p.created_at),
    }


def customer(c):
    return {
        "id": c.id, "name": c.name, "phone": c.phone, "address": c.address, "email": c.email,
        "category": c.category, "notes": c.notes, "status": c.status, "archived": c.archived,
        "balance": c.balance, "totalDebt": c.total_debt, "totalPaid": c.total_paid,
        "txnCount": c.txn_count, "createdAt": iso(c.created_at),
    }


def txn(t):
    return {
        "id": t.id, "customerId": t.customer_id, "customerName": t.customer_name, "type": t.type,
        "amount": t.amount, "note": t.note, "date": iso(t.date), "user": t.user,
        "balanceBefore": t.balance_before, "balanceAfter": t.balance_after,
        "deleted": t.deleted, "createdAt": iso(t.created_at),
    }


def order(o):
    return {
        "id": o.id, "customerName": o.customer_name, "customerPhone": o.customer_phone,
        "customerAddress": o.customer_address, "notes": o.notes, "items": o.items or [],
        "total": o.total, "status": o.status, "paid": o.paid, "createdAt": iso(o.created_at),
    }
