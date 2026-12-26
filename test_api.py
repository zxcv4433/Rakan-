import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["TAJIRLY_DB"] = f"sqlite:///{_tmp}/t.db"
os.environ["TAJIRLY_SECRET"] = "test-secret-0123456789-abcdefghijklmnop"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
_n = 0


def make_user():
    global _n
    _n += 1
    r = client.post("/api/auth/register", json={"email": f"u{_n}@x.com", "password": "password123", "name": f"U{_n}", "shopName": "متجر"})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["user"]["id"], {"Authorization": f"Bearer {d['token']}"}


@pytest.fixture()
def auth():
    return make_user()


def test_auth_flow():
    r = client.post("/api/auth/register", json={"email": "a@b.co", "password": "short"})
    assert r.status_code == 400
    r = client.post("/api/auth/register", json={"email": "bad", "password": "password123"})
    assert r.status_code == 400
    client.post("/api/auth/register", json={"email": "dup@b.co", "password": "password123"})
    assert client.post("/api/auth/register", json={"email": "DUP@b.co", "password": "password123"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "dup@b.co", "password": "wrong-pass"}).status_code == 401
    ok = client.post("/api/auth/login", json={"email": "dup@b.co", "password": "password123"})
    assert ok.status_code == 200
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert client.get("/api/me", headers={"Authorization": f"Bearer {ok.json()['token']}"}).status_code == 200


def test_debt_balance_chain(auth):
    _, h = auth
    c = client.post("/api/customers", json={"name": "أحمد", "openingBalance": 100}, headers=h).json()
    assert c["balance"] == 100 and c["txnCount"] == 1
    cid = c["id"]
    r = client.post(f"/api/customers/{cid}/transactions", json={"type": "charge", "amount": 50}, headers=h).json()
    assert r["transaction"]["balanceBefore"] == 100 and r["transaction"]["balanceAfter"] == 150
    r = client.post(f"/api/customers/{cid}/transactions", json={"type": "payment", "amount": 70}, headers=h).json()
    assert r["customer"]["balance"] == 80
    assert r["customer"]["totalDebt"] == 150 and r["customer"]["totalPaid"] == 70
    for typ, amt in (("return", 10), ("discount", 5)):
        r = client.post(f"/api/customers/{cid}/transactions", json={"type": typ, "amount": amt}, headers=h).json()
    assert r["customer"]["balance"] == 65


def test_delete_txn_recomputes_chain(auth):
    _, h = auth
    cid = client.post("/api/customers", json={"name": "س"}, headers=h).json()["id"]
    t1 = client.post(f"/api/customers/{cid}/transactions", json={"type": "charge", "amount": 100}, headers=h).json()["transaction"]
    client.post(f"/api/customers/{cid}/transactions", json={"type": "payment", "amount": 30}, headers=h)
    d = client.delete(f"/api/transactions/{t1['id']}", headers=h).json()
    assert d["customer"]["balance"] == -30
    rows = client.get(f"/api/customers/{cid}/transactions", headers=h).json()
    assert len(rows) == 1 and rows[0]["balanceBefore"] == 0 and rows[0]["balanceAfter"] == -30


def test_txn_validation(auth):
    _, h = auth
    cid = client.post("/api/customers", json={"name": "س"}, headers=h).json()["id"]
    for body in ({"type": "bogus", "amount": 5}, {"type": "charge", "amount": 0}, {"type": "charge", "amount": -3},
                 {"type": "charge", "amount": "abc"}, {"type": "charge", "amount": "nan"}):
        assert client.post(f"/api/customers/{cid}/transactions", json=body, headers=h).status_code == 400


def test_tenant_isolation():
    _, h1 = make_user()
    _, h2 = make_user()
    cid = client.post("/api/customers", json={"name": "خاص"}, headers=h1).json()["id"]
    pid = client.post("/api/products", json={"name": "منتج", "price": 5}, headers=h1).json()["id"]
    t = client.post(f"/api/customers/{cid}/transactions", json={"type": "charge", "amount": 9}, headers=h1).json()["transaction"]
    assert client.get(f"/api/customers/{cid}", headers=h2).status_code == 404
    assert client.put(f"/api/customers/{cid}", json={"name": "x"}, headers=h2).status_code == 404
    assert client.delete(f"/api/customers/{cid}", headers=h2).status_code == 404
    assert client.post(f"/api/customers/{cid}/transactions", json={"type": "charge", "amount": 1}, headers=h2).status_code == 404
    assert client.delete(f"/api/transactions/{t['id']}", headers=h2).status_code == 404
    assert client.put(f"/api/products/{pid}", json={"name": "x"}, headers=h2).status_code == 404
    assert client.delete(f"/api/products/{pid}", headers=h2).status_code == 404
    assert client.get("/api/customers", headers=h2).json() == []
    assert client.get("/api/products", headers=h2).json() == []


def test_products_crud_and_validation(auth):
    _, h = auth
    assert client.post("/api/products", json={"name": "  ", "price": 1}, headers=h).status_code == 400
    p = client.post("/api/products", json={"name": "سماعة", "price": "12.345", "stock": 3, "attr1": "سوني"}, headers=h).json()
    assert p["price"] == 12.35 and p["stock"] == 3 and p["active"] is True
    p2 = client.put(f"/api/products/{p['id']}", json={"price": -5, "stock": ""}, headers=h).json()
    assert p2["price"] == 0 and p2["stock"] is None
    assert client.put(f"/api/products/{p['id']}", json={"name": ""}, headers=h).status_code == 400


def test_public_shop_and_orders(auth):
    mid, h = auth
    a = client.post("/api/products", json={"name": "أ", "price": 10, "stock": 5}, headers=h).json()["id"]
    b = client.post("/api/products", json={"name": "ب", "price": 2.5}, headers=h).json()["id"]
    hidden = client.post("/api/products", json={"name": "مخفي", "price": 1, "active": False}, headers=h).json()["id"]

    pub = client.get(f"/api/public/shop/{mid}")
    assert pub.status_code == 200
    names = {p["name"] for p in pub.json()["products"]}
    assert names == {"أ", "ب"}
    assert "stock" not in pub.json()["products"][0]
    assert client.get("/api/public/shop/999999").status_code == 404

    url = f"/api/public/shop/{mid}/orders"
    base = {"customerName": "زبون", "customerPhone": "777123456"}
    assert client.post(url, json={**base, "items": []}).status_code == 400
    assert client.post(url, json={**base, "items": [{"productId": a, "qty": 6}]}).status_code == 400  # فوق المخزون
    assert client.post(url, json={**base, "items": [{"productId": hidden, "qty": 1}]}).status_code == 400
    assert client.post(url, json={**base, "items": [{"productId": a, "qty": 0}]}).status_code == 400
    assert client.post(url, json={"customerName": "", "customerPhone": "1", "items": [{"productId": a, "qty": 1}]}).status_code == 400
    # السعر يؤخذ من الخادم وليس من العميل
    r = client.post(url, json={**base, "items": [{"productId": a, "qty": 2, "price": 0.01}, {"productId": b, "qty": 2}]})
    assert r.status_code == 200 and r.json()["total"] == 25.0
    # طلب فاشل لا يخصم مخزوناً
    assert client.post(url, json={**base, "items": [{"productId": a, "qty": 1}, {"productId": 99999, "qty": 1}]}).status_code == 400
    prods = {p["id"]: p for p in client.get("/api/products", headers=h).json()}
    assert prods[a]["stock"] == 3

    oid = r.json()["orderId"]
    assert client.put(f"/api/orders/{oid}", json={"status": "weird"}, headers=h).status_code == 400
    client.put(f"/api/orders/{oid}", json={"status": "cancelled"}, headers=h)
    assert {p["id"]: p for p in client.get("/api/products", headers=h).json()}[a]["stock"] == 5  # أُعيد المخزون
    client.put(f"/api/orders/{oid}", json={"status": "cancelled"}, headers=h)  # تكرار لا يضاعف
    assert {p["id"]: p for p in client.get("/api/products", headers=h).json()}[a]["stock"] == 5
    client.put(f"/api/orders/{oid}", json={"status": "confirmed", "paid": True}, headers=h)
    assert {p["id"]: p for p in client.get("/api/products", headers=h).json()}[a]["stock"] == 3


def test_stats(auth):
    _, h = auth
    c1 = client.post("/api/customers", json={"name": "1", "openingBalance": 200}, headers=h).json()["id"]
    c2 = client.post("/api/customers", json={"name": "2", "openingBalance": 50}, headers=h).json()["id"]
    client.post(f"/api/customers/{c1}/transactions", json={"type": "payment", "amount": 80}, headers=h)
    client.post(f"/api/customers/{c2}/transactions", json={"type": "payment", "amount": 50}, headers=h)
    s = client.get("/api/stats", headers=h).json()
    assert s["totalOwed"] == 120 and s["debtors"] == 1 and s["customers"] == 2 and s["collectedToday"] == 130


def test_shop_settings(auth):
    _, h = auth
    r = client.put("/api/shop", json={"shopName": "بقالة النور", "storeType": "grocery", "currency": "YER", "phone": "777"}, headers=h).json()
    assert r["storeType"] == "grocery" and r["currencySymbol"] == "ر.ي" and r["currencyDecimals"] == 0
    r = client.put("/api/shop", json={"storeType": "nope", "currency": "XXX"}, headers=h).json()
    assert r["storeType"] == "grocery" and r["currency"] == "YER"


def test_backup_roundtrip_and_replace():
    _, h1 = make_user()
    cid = client.post("/api/customers", json={"name": "عميل", "openingBalance": 40}, headers=h1).json()["id"]
    client.post(f"/api/customers/{cid}/transactions", json={"type": "payment", "amount": 15}, headers=h1)
    client.post("/api/products", json={"name": "م", "price": 3}, headers=h1)
    snap = client.get("/api/backup", headers=h1).json()
    assert snap["format"] == "tajirly-backup"

    _, h2 = make_user()
    r = client.post("/api/restore", json={"data": snap}, headers=h2)
    assert r.status_code == 200 and r.json()["customers"] == 1 and r.json()["transactions"] == 2
    c = client.get("/api/customers", headers=h2).json()[0]
    assert c["balance"] == 25 and c["totalPaid"] == 15
    # الاستعادة مرتين بوضع replace لا تكرر البيانات
    client.post("/api/restore", json={"data": snap, "mode": "replace"}, headers=h2)
    assert len(client.get("/api/customers", headers=h2).json()) == 1
    assert len(client.get("/api/products", headers=h2).json()) == 1
    assert client.post("/api/restore", json={"data": {"junk": 1}}, headers=h2).status_code == 400


def test_restore_whacka_style_backup(auth):
    """نسخة بصيغة snake_case مثل التي كان يصدّرها تطبيق whacka، مع سجلات تالفة."""
    _, h = auth
    data = {"collections": {
        "customers": [{"id": "c1", "name": "خالد", "category": "wholesale", "total_debt": 300, "balance": 999},
                      {"id": "c2", "name": ""}, {"id": "c3", "name": "سالم"}],
        "debt_transactions": [
            {"customer_id": "c1", "type": "charge", "amount": 300, "created_at": 1700000000000},
            {"customer_id": "c1", "type": "payment", "amount": 100},
            {"customer_id": "c1", "type": "bogus", "amount": 5},
            {"customer_id": "ghost", "type": "charge", "amount": 5},
            {"customer_id": "c1", "type": "charge", "amount": 7, "deleted": True},
        ],
        "products": [{"name": "كريم", "price": 9, "image": "https://x/y.png", "store_type": "pharmacy"}, {"price": 1}],
        "orders": [{"customer_name": "ن", "total": 20, "status": "delivered", "items": [{"name": "k", "qty": 1}]}],
    }}
    r = client.post("/api/restore", json=data, headers=h).json()
    assert r == {"customers": 2, "transactions": 2, "products": 1, "orders": 1, "skipped": 5}
    cs = {c["name"]: c for c in client.get("/api/customers", headers=h).json()}
    assert cs["خالد"]["balance"] == 200 and cs["خالد"]["category"] == "wholesale"  # الرصيد يُعاد حسابه لا يُنسخ
    assert client.get("/api/products", headers=h).json()[0]["imageUrl"] == "https://x/y.png"


def test_storefront_page_and_headers():
    r = client.get("/shop/1")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert "innerHTML" not in r.text


def test_restore_exact_original_envelope(auth):
    """غلاف ملف النسخة كما يصدّره تطبيق whacka: format/version/counts/collections ومعرّفات نصية وmerchantId مختلف."""
    _, h = auth
    snap = {
        "format": "tajirly-backup", "version": 1, "app": "Tajirly", "merchantId": "uuid-of-old-account",
        "createdAt": "2026-10-01T10:00:00.000Z", "counts": {"customers": 1, "debt_transactions": 2},
        "collections": {
            "customers": [{"id": "9f1c-aa", "name": "فهد", "phone": "777", "category": "retail", "status": "active",
                           "archived": False, "balance": 0, "totalDebt": 0, "totalPaid": 0, "txnCount": 0,
                           "createdAt": "2026-09-01T08:00:00.000Z"}],
            "debt_transactions": [
                {"id": "t1", "customerId": "9f1c-aa", "customerName": "فهد", "type": "opening", "amount": 500,
                 "date": "2026-09-01T08:00:00.000Z", "deleted": False},
                {"id": "t2", "customerId": "9f1c-aa", "customerName": "فهد", "type": "payment", "amount": 120,
                 "date": "2026-09-05T09:30:00.000Z", "balanceBefore": 500, "balanceAfter": 380, "deleted": False},
            ],
            "products": [], "orders": [], "paymentLinks": [], "campaigns": [],
        },
    }
    r = client.post("/api/restore", json={"data": snap, "mode": "replace"}, headers=h)
    assert r.status_code == 200 and r.json()["customers"] == 1 and r.json()["transactions"] == 2
    c = client.get("/api/customers", headers=h).json()[0]
    assert c["name"] == "فهد" and c["balance"] == 380 and c["totalPaid"] == 120 and c["txnCount"] == 2


def test_login_throttle_and_reset():
    from app.main import login_limiter
    client.post("/api/auth/register", json={"email": "thr@x.com", "password": "password123"})
    for _ in range(10):
        assert client.post("/api/auth/login", json={"email": "thr@x.com", "password": "bad-password"}).status_code == 401
    # بعد 10 محاولات فاشلة يُحظر حتى لو كانت كلمة المرور صحيحة
    assert client.post("/api/auth/login", json={"email": "thr@x.com", "password": "password123"}).status_code == 429
    # بريد آخر من نفس الجهاز غير متأثر
    client.post("/api/auth/register", json={"email": "other@x.com", "password": "password123"})
    assert client.post("/api/auth/login", json={"email": "other@x.com", "password": "password123"}).status_code == 200
    login_limiter.hits.clear()
    assert client.post("/api/auth/login", json={"email": "thr@x.com", "password": "password123"}).status_code == 200


def test_login_success_resets_counter():
    from app.main import login_limiter
    client.post("/api/auth/register", json={"email": "rs@x.com", "password": "password123"})
    for _ in range(9):
        client.post("/api/auth/login", json={"email": "rs@x.com", "password": "nope-nope"})
    assert client.post("/api/auth/login", json={"email": "rs@x.com", "password": "password123"}).status_code == 200
    for _ in range(9):  # العدّاد صُفّر بعد النجاح فلا يُحظر
        assert client.post("/api/auth/login", json={"email": "rs@x.com", "password": "nope-nope"}).status_code == 401
    login_limiter.hits.clear()


def test_public_order_rate_limit():
    from app.main import order_limiter
    mid, h = make_user()
    pid = client.post("/api/products", json={"name": "ك", "price": 1}, headers=h).json()["id"]
    order_limiter.hits.clear()
    body = {"customerName": "ز", "customerPhone": "777123456", "items": [{"productId": pid, "qty": 1}]}
    for _ in range(30):
        assert client.post(f"/api/public/shop/{mid}/orders", json=body).status_code == 200
    assert client.post(f"/api/public/shop/{mid}/orders", json=body).status_code == 429
    order_limiter.hits.clear()
