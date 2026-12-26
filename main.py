import os
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import serializers as sz
from .db import Base, engine, get_db
from .meta import CURRENCIES, ORDER_STATUSES, SIGN, STORE_TYPES, TXN_TYPES
from .models import Customer, DebtTransaction, Order, Product, ShopProfile, User, now
from .security import current_user, hash_password, make_token, verify_password

Base.metadata.create_all(engine)
app = FastAPI(title="Tajirly API", version="1.0.0")

STORE_IDS = {s["id"] for s in STORE_TYPES}
CUR_CODES = {c["code"] for c in CURRENCIES}
STOREFRONT_HTML = (Path(__file__).parent / "storefront.html").read_text(encoding="utf-8")


# ───────────── تحديد المعدّل (في الذاكرة) ─────────────
class Limiter:
    """حدّ بسيط للمحاولات ضمن نافذة زمنية. يُصفَّر عند إعادة تشغيل الخادم."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self.hits: dict[str, deque] = defaultdict(deque)

    def blocked(self, key: str) -> bool:
        q = self.hits.get(key)
        if not q:
            return False
        cutoff = time.monotonic() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            del self.hits[key]
            return False
        return len(q) >= self.limit

    def hit(self, key: str):
        if len(self.hits) > 10_000:  # سقف للذاكرة ضد مفاتيح عشوائية
            self.hits.clear()
        self.hits[key].append(time.monotonic())

    def reset(self, key: str):
        self.hits.pop(key, None)


login_limiter = Limiter(limit=10, window=300)     # 10 محاولات فاشلة / 5 دقائق لكل (IP + بريد)
order_limiter = Limiter(limit=30, window=3600)    # 30 طلباً / ساعة لكل IP


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


# ───────────── أدوات مساعدة ─────────────
def txt(v, n=500) -> str:
    return "" if v is None else str(v).strip()[:n]


def num(v, default=0.0) -> float:
    try:
        x = float(v)
        return x if x == x and abs(x) < 1e12 else default
    except (TypeError, ValueError):
        return default


def boolean(v, default=False) -> bool:
    if isinstance(v, bool):
        return v
    if v in (None, ""):
        return default
    return str(v).lower() in ("1", "true", "yes")


def parse_dt(v) -> datetime:
    if v in (None, ""):
        return now()
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=timezone.utc).replace(tzinfo=None)
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d
    except (ValueError, OSError, OverflowError):
        return now()


def owned(db: Session, model, id_: int, user: User):
    obj = db.get(model, id_)
    if not obj or obj.merchant_id != user.id:
        raise HTTPException(404, "غير موجود")
    return obj


def recompute(db: Session, c: Customer):
    """يعيد حساب أرصدة العميل وسلسلة الرصيد (قبل/بعد) من الحركات غير المحذوفة."""
    txs = db.scalars(
        select(DebtTransaction)
        .where(DebtTransaction.customer_id == c.id, DebtTransaction.deleted == False)  # noqa: E712
        .order_by(DebtTransaction.id)
    ).all()
    bal = debt = paid = 0.0
    for t in txs:
        s = SIGN.get(t.type, 1)
        t.balance_before = round(bal, 2)
        bal = round(bal + s * t.amount, 2)
        t.balance_after = bal
        if s > 0:
            debt += t.amount
        else:
            paid += t.amount
    c.balance, c.total_debt, c.total_paid, c.txn_count = bal, round(debt, 2), round(paid, 2), len(txs)


# ───────────── عام ─────────────
@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/meta")
def meta():
    return {
        "storeTypes": STORE_TYPES, "currencies": CURRENCIES,
        "txnTypes": {k: {"label": v[0], "sign": v[1]} for k, v in TXN_TYPES.items()},
        "orderStatuses": ORDER_STATUSES,
    }


# ───────────── الحساب ─────────────
@app.post("/api/auth/register")
def register(body: dict = Body(...), db: Session = Depends(get_db)):
    if os.getenv("TAJIRLY_ALLOW_REGISTER", "1") != "1":
        raise HTTPException(403, "التسجيل مغلق على هذا الخادم")
    email = txt(body.get("email"), 200).lower()
    pw = str(body.get("password") or "")
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(400, "البريد الإلكتروني غير صالح")
    if len(pw) < 8:
        raise HTTPException(400, "كلمة المرور يجب ألا تقل عن 8 أحرف")
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "هذا البريد مسجل مسبقاً")
    u = User(email=email, name=txt(body.get("name"), 120), password_hash=hash_password(pw))
    db.add(u)
    db.flush()
    db.add(ShopProfile(merchant_id=u.id, shop_name=txt(body.get("shopName"), 120) or "متجري"))
    db.commit()
    return {"token": make_token(u.id), "user": sz.user(u)}


@app.post("/api/auth/login")
def login(request: Request, body: dict = Body(...), db: Session = Depends(get_db)):
    email = txt(body.get("email"), 200).lower()
    key = f"{client_ip(request)}|{email}"
    if login_limiter.blocked(key):
        raise HTTPException(429, "محاولات كثيرة. حاول مرة أخرى بعد بضع دقائق")
    u = db.scalar(select(User).where(User.email == email))
    if not u or not verify_password(str(body.get("password") or ""), u.password_hash):
        login_limiter.hit(key)
        raise HTTPException(401, "البريد أو كلمة المرور غير صحيحة")
    login_limiter.reset(key)
    return {"token": make_token(u.id), "user": sz.user(u)}


@app.get("/api/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(ShopProfile, user.id)
    return {"user": sz.user(user), "shop": sz.shop(s)}


# ───────────── المتجر ─────────────
@app.get("/api/shop")
def get_shop(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return sz.shop(db.get(ShopProfile, user.id))


@app.put("/api/shop")
def put_shop(body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(ShopProfile, user.id)
    if "shopName" in body and txt(body["shopName"], 120):
        s.shop_name = txt(body["shopName"], 120)
    if body.get("storeType") in STORE_IDS:
        s.store_type = body["storeType"]
    if body.get("currency") in CUR_CODES:
        s.currency = body["currency"]
    for key, attr, n in (("phone", "phone", 40), ("whatsapp", "whatsapp", 40), ("address", "address", 300), ("tagline", "tagline", 200)):
        if key in body:
            setattr(s, attr, txt(body[key], n))
    db.commit()
    return sz.shop(s)


# ───────────── المنتجات ─────────────
def fill_product(p: Product, b: dict):
    if "name" in b:
        p.name = txt(b["name"], 200)
    if "price" in b:
        p.price = max(0.0, round(num(b["price"]), 2))
    for k, a, n in (("description", "description", 2000), ("imageUrl", "image_url", 500), ("category", "category", 100),
                    ("attr1", "attr1", 200), ("attr2", "attr2", 200)):
        if k in b:
            setattr(p, a, txt(b[k], n))
    if b.get("storeType") in STORE_IDS:
        p.store_type = b["storeType"]
    if "stock" in b:
        p.stock = None if b["stock"] in (None, "") else max(0, int(num(b["stock"])))
    if "active" in b:
        p.active = boolean(b["active"], True)


@app.get("/api/products")
def list_products(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Product).where(Product.merchant_id == user.id).order_by(Product.id.desc())).all()
    return [sz.product(p) for p in rows]


@app.post("/api/products")
def create_product(body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not txt(body.get("name")):
        raise HTTPException(400, "اسم المنتج مطلوب")
    shop = db.get(ShopProfile, user.id)
    p = Product(merchant_id=user.id, name="", store_type=shop.store_type)
    fill_product(p, body)
    db.add(p)
    db.commit()
    return sz.product(p)


@app.put("/api/products/{pid}")
def update_product(pid: int, body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = owned(db, Product, pid, user)
    fill_product(p, body)
    if not p.name:
        raise HTTPException(400, "اسم المنتج مطلوب")
    db.commit()
    return sz.product(p)


@app.delete("/api/products/{pid}")
def delete_product(pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    db.delete(owned(db, Product, pid, user))
    db.commit()
    return {"ok": True}


# ───────────── العملاء والديون ─────────────
def fill_customer(c: Customer, b: dict):
    for k, n in (("name", 200), ("phone", 40), ("address", 300), ("email", 200), ("notes", 2000)):
        if k in b:
            setattr(c, k, txt(b[k], n))
    if b.get("category") in ("retail", "wholesale"):
        c.category = b["category"]
    if b.get("status") in ("active", "inactive"):
        c.status = b["status"]


@app.get("/api/customers")
def list_customers(archived: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(Customer).where(Customer.merchant_id == user.id, Customer.archived == archived).order_by(Customer.name)
    ).all()
    return [sz.customer(c) for c in rows]


@app.post("/api/customers")
def create_customer(body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not txt(body.get("name")):
        raise HTTPException(400, "اسم العميل مطلوب")
    c = Customer(merchant_id=user.id, name="")
    fill_customer(c, body)
    db.add(c)
    db.flush()
    opening = round(num(body.get("openingBalance")), 2)
    if opening > 0:
        db.add(DebtTransaction(merchant_id=user.id, customer_id=c.id, customer_name=c.name, type="opening",
                               amount=opening, note="رصيد افتتاحي", user=user.name or user.email))
        db.flush()
        recompute(db, c)
    db.commit()
    return sz.customer(c)


@app.get("/api/customers/{cid}")
def get_customer(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return sz.customer(owned(db, Customer, cid, user))


@app.put("/api/customers/{cid}")
def update_customer(cid: int, body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned(db, Customer, cid, user)
    fill_customer(c, body)
    if not c.name:
        raise HTTPException(400, "اسم العميل مطلوب")
    if "archived" in body:
        c.archived = boolean(body["archived"])
    db.execute(DebtTransaction.__table__.update().where(DebtTransaction.customer_id == c.id).values(customer_name=c.name))
    db.commit()
    return sz.customer(c)


@app.delete("/api/customers/{cid}")
def delete_customer(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned(db, Customer, cid, user)
    db.execute(delete(DebtTransaction).where(DebtTransaction.customer_id == c.id))
    db.delete(c)
    db.commit()
    return {"ok": True}


@app.get("/api/customers/{cid}/transactions")
def list_txns(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned(db, Customer, cid, user)
    rows = db.scalars(
        select(DebtTransaction)
        .where(DebtTransaction.customer_id == c.id, DebtTransaction.deleted == False)  # noqa: E712
        .order_by(DebtTransaction.id.desc())
    ).all()
    return [sz.txn(t) for t in rows]


@app.post("/api/customers/{cid}/transactions")
def add_txn(cid: int, body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = owned(db, Customer, cid, user)
    typ = body.get("type")
    amount = round(num(body.get("amount")), 2)
    if typ not in SIGN:
        raise HTTPException(400, "نوع الحركة غير صالح")
    if amount <= 0:
        raise HTTPException(400, "المبلغ يجب أن يكون أكبر من صفر")
    t = DebtTransaction(merchant_id=user.id, customer_id=c.id, customer_name=c.name, type=typ, amount=amount,
                        note=txt(body.get("note"), 500), date=parse_dt(body.get("date")), user=user.name or user.email)
    db.add(t)
    db.flush()
    recompute(db, c)
    db.commit()
    return {"transaction": sz.txn(t), "customer": sz.customer(c)}


@app.delete("/api/transactions/{tid}")
def delete_txn(tid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    t = owned(db, DebtTransaction, tid, user)
    t.deleted = True
    db.flush()
    c = db.get(Customer, t.customer_id)
    recompute(db, c)
    db.commit()
    return {"customer": sz.customer(c)}


# ───────────── الطلبات ─────────────
@app.get("/api/orders")
def list_orders(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Order).where(Order.merchant_id == user.id).order_by(Order.id.desc())).all()
    return [sz.order(o) for o in rows]


def _restock(db: Session, o: Order, sign: int):
    for it in o.items or []:
        p = db.get(Product, it.get("productId")) if isinstance(it, dict) and it.get("productId") else None
        if p and p.merchant_id == o.merchant_id and p.stock is not None:
            p.stock = max(0, p.stock + sign * int(it.get("qty") or 0))


@app.put("/api/orders/{oid}")
def update_order(oid: int, body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    o = owned(db, Order, oid, user)
    st = body.get("status")
    if st is not None:
        if st not in ORDER_STATUSES:
            raise HTTPException(400, "حالة غير صالحة")
        if st == "cancelled" and o.status != "cancelled":
            _restock(db, o, +1)
        elif o.status == "cancelled" and st != "cancelled":
            _restock(db, o, -1)
        o.status = st
    if "paid" in body:
        o.paid = boolean(body["paid"])
    db.commit()
    return sz.order(o)


@app.delete("/api/orders/{oid}")
def delete_order(oid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    db.delete(owned(db, Order, oid, user))
    db.commit()
    return {"ok": True}


# ───────────── لوحة التحكم ─────────────
@app.get("/api/stats")
def stats(since: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    mid = user.id
    start = parse_dt(since) if since else datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    owed = db.scalar(select(func.coalesce(func.sum(Customer.balance), 0)).where(
        Customer.merchant_id == mid, Customer.archived == False, Customer.balance > 0)) or 0  # noqa: E712
    debtors = db.scalar(select(func.count()).select_from(Customer).where(
        Customer.merchant_id == mid, Customer.archived == False, Customer.balance > 0)) or 0  # noqa: E712
    customers = db.scalar(select(func.count()).select_from(Customer).where(
        Customer.merchant_id == mid, Customer.archived == False)) or 0  # noqa: E712
    products = db.scalar(select(func.count()).select_from(Product).where(Product.merchant_id == mid)) or 0
    new_orders = db.scalar(select(func.count()).select_from(Order).where(Order.merchant_id == mid, Order.status == "new")) or 0
    collected = db.scalar(select(func.coalesce(func.sum(DebtTransaction.amount), 0)).where(
        DebtTransaction.merchant_id == mid, DebtTransaction.type == "payment",
        DebtTransaction.deleted == False, DebtTransaction.date >= start)) or 0  # noqa: E712
    return {"totalOwed": round(owed, 2), "debtors": debtors, "customers": customers, "products": products,
            "newOrders": new_orders, "collectedToday": round(collected, 2)}


# ───────────── المتجر العام (للزبائن) ─────────────
@app.get("/api/public/shop/{merchant_id}")
def public_shop(merchant_id: int, db: Session = Depends(get_db)):
    s = db.get(ShopProfile, merchant_id)
    if not s:
        raise HTTPException(404, "المتجر غير موجود")
    st = next((t for t in STORE_TYPES if t["id"] == s.store_type), STORE_TYPES[0])
    rows = db.scalars(select(Product).where(Product.merchant_id == merchant_id, Product.active == True)  # noqa: E712
                      .order_by(Product.id.desc())).all()
    shop = sz.shop(s)
    shop.update({"accent": st["accent"], "attr1Label": st["attr1"], "attr2Label": st["attr2"], "categories": st["categories"]})
    return {
        "shop": shop,
        "products": [{
            "id": p.id, "name": p.name, "price": p.price, "description": p.description, "imageUrl": p.image_url,
            "category": p.category, "attr1": p.attr1, "attr2": p.attr2, "inStock": p.stock is None or p.stock > 0,
        } for p in rows],
    }


@app.post("/api/public/shop/{merchant_id}/orders")
def public_order(merchant_id: int, request: Request, body: dict = Body(...), db: Session = Depends(get_db)):
    if not db.get(ShopProfile, merchant_id):
        raise HTTPException(404, "المتجر غير موجود")
    ip = client_ip(request)
    if order_limiter.blocked(ip):
        raise HTTPException(429, "طلبات كثيرة من جهازك. حاول لاحقاً")
    order_limiter.hit(ip)
    name, phone = txt(body.get("customerName"), 200), txt(body.get("customerPhone"), 40)
    if not name or len(phone) < 6:
        raise HTTPException(400, "الاسم ورقم الهاتف مطلوبان")
    raw = body.get("items")
    if not isinstance(raw, list) or not raw or len(raw) > 50:
        raise HTTPException(400, "السلة فارغة")
    items, total = [], 0.0
    for r in raw:
        if not isinstance(r, dict):
            raise HTTPException(400, "عنصر غير صالح")
        p = db.get(Product, int(num(r.get("productId"), -1)))
        qty = int(num(r.get("qty"), 0))
        if not p or p.merchant_id != merchant_id or not p.active or not (1 <= qty <= 99):
            raise HTTPException(400, "أحد المنتجات غير متاح")
        if p.stock is not None and qty > p.stock:
            raise HTTPException(400, f"الكمية المتاحة من «{p.name}» هي {p.stock} فقط")
        items.append({"productId": p.id, "name": p.name, "price": p.price, "qty": qty})
        total += p.price * qty
    for it in items:  # خصم المخزون بعد التحقق من الجميع
        p = db.get(Product, it["productId"])
        if p.stock is not None:
            p.stock -= it["qty"]
    o = Order(merchant_id=merchant_id, customer_name=name, customer_phone=phone,
              customer_address=txt(body.get("customerAddress"), 300), notes=txt(body.get("notes"), 500),
              items=items, total=round(total, 2))
    db.add(o)
    db.commit()
    return {"orderId": o.id, "total": o.total}


@app.get("/shop/{merchant_id}", response_class=HTMLResponse)
def storefront(merchant_id: int):
    return HTMLResponse(STOREFRONT_HTML, headers={
        "Content-Security-Policy": "default-src 'none'; img-src https: http: data:; style-src 'unsafe-inline'; "
                                   "script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        "Referrer-Policy": "no-referrer",
    })


# ───────────── النسخ الاحتياطي والاستعادة ─────────────
@app.get("/api/backup")
def backup(user: User = Depends(current_user), db: Session = Depends(get_db)):
    mid = user.id
    q = lambda m: db.scalars(select(m).where(m.merchant_id == mid).order_by(m.id)).all()  # noqa: E731
    return {
        "format": "tajirly-backup", "version": 1, "app": "Tajirly", "createdAt": sz.iso(now()), "merchantId": mid,
        "collections": {
            "customers": [sz.customer(c) for c in q(Customer)],
            "debt_transactions": [sz.txn(t) for t in q(DebtTransaction)],
            "products": [sz.product(p) for p in q(Product)],
            "orders": [sz.order(o) for o in q(Order)],
            "shopProfile": [sz.shop(db.get(ShopProfile, mid))],
        },
    }


def _g(rec: dict, *keys, default=None):
    for k in keys:
        if k in rec and rec[k] is not None:
            return rec[k]
    return default


@app.post("/api/restore")
def restore(body: dict = Body(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    cols = data.get("collections") if isinstance(data.get("collections"), dict) else data
    mode = body.get("mode", "merge")
    mid = user.id

    def rows(name):
        v = cols.get(name)
        return [r for r in v if isinstance(r, dict)][:20000] if isinstance(v, list) else []

    if not any(rows(n) for n in ("customers", "products", "orders", "debt_transactions", "shopProfile")):
        raise HTTPException(400, "الملف لا يبدو نسخة احتياطية صالحة")
    counts = {"customers": 0, "transactions": 0, "products": 0, "orders": 0, "skipped": 0}
    try:
        if mode == "replace":
            for m in (DebtTransaction, Customer, Product, Order):
                db.execute(delete(m).where(m.merchant_id == mid))

        sp = rows("shopProfile")
        if sp:
            s, r = db.get(ShopProfile, mid), sp[0]
            if txt(_g(r, "shopName", "name")):
                s.shop_name = txt(_g(r, "shopName", "name"), 120)
            if _g(r, "storeType") in STORE_IDS:
                s.store_type = r["storeType"]
            if _g(r, "currency") in CUR_CODES:
                s.currency = r["currency"]
            for k in ("phone", "whatsapp", "address", "tagline"):
                if txt(r.get(k)):
                    setattr(s, k, txt(r[k], 300))

        cmap, touched = {}, set()
        for r in rows("customers"):
            if not txt(r.get("name")):
                counts["skipped"] += 1
                continue
            c = Customer(merchant_id=mid, name="")
            fill_customer(c, r)
            c.archived = boolean(r.get("archived"))
            c.balance = num(r.get("balance"))
            c.total_debt = num(_g(r, "totalDebt", "total_debt"))
            c.total_paid = num(_g(r, "totalPaid", "total_paid"))
            c.txn_count = int(num(_g(r, "txnCount", "txn_count")))
            c.created_at = parse_dt(_g(r, "createdAt", "created_at"))
            db.add(c)
            db.flush()
            cmap[str(r.get("id"))] = c
            counts["customers"] += 1

        for r in rows("debt_transactions"):
            c = cmap.get(str(_g(r, "customerId", "customer_id")))
            typ, amount = r.get("type"), round(num(r.get("amount")), 2)
            if not c or typ not in SIGN or amount <= 0 or boolean(r.get("deleted")):
                counts["skipped"] += 1
                continue
            db.add(DebtTransaction(merchant_id=mid, customer_id=c.id, customer_name=c.name, type=typ, amount=amount,
                                   note=txt(r.get("note"), 500), date=parse_dt(_g(r, "date", "createdAt")),
                                   user=txt(r.get("user"), 120)))
            touched.add(c.id)
            counts["transactions"] += 1
        db.flush()
        for c in cmap.values():
            if c.id in touched:
                recompute(db, c)

        for r in rows("products"):
            if not txt(r.get("name")):
                counts["skipped"] += 1
                continue
            p = Product(merchant_id=mid, name="")
            fill_product(p, {"name": r.get("name"), "price": r.get("price"), "description": r.get("description"),
                             "imageUrl": _g(r, "imageUrl", "image", "image_url"), "category": r.get("category"),
                             "attr1": r.get("attr1"), "attr2": r.get("attr2"), "storeType": _g(r, "storeType", "store_type"),
                             "stock": r.get("stock"), "active": _g(r, "active", default=True)})
            db.add(p)
            counts["products"] += 1

        for r in rows("orders"):
            items = r.get("items") if isinstance(r.get("items"), list) else []
            st = r.get("status")
            db.add(Order(merchant_id=mid, customer_name=txt(_g(r, "customerName", "customer_name", "name"), 200),
                         customer_phone=txt(_g(r, "customerPhone", "customer_phone", "phone"), 40),
                         customer_address=txt(_g(r, "customerAddress", "customer_address", "address"), 300),
                         notes=txt(r.get("notes"), 500), items=items, total=num(r.get("total")),
                         status=st if st in ORDER_STATUSES else "new", paid=boolean(r.get("paid")),
                         created_at=parse_dt(_g(r, "createdAt", "created_at"))))
            counts["orders"] += 1
        db.commit()
    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise HTTPException(400, "تعذّرت استعادة النسخة: بنية الملف غير مدعومة")
    return counts
