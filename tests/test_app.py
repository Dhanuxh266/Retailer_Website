"""End-to-end tests for FreshMart (Supabase Postgres backend mocked in-memory when offline)."""

from __future__ import annotations

import copy
import os
import re
import unittest
from unittest.mock import patch

# Provide a dummy URL only if not already set so import-time checks never fail
os.environ.setdefault("SHOP_SECRET_KEY", "test_secret_key_for_unit_tests_32chars")

import app as app_module  # noqa: E402
import db as db_module  # noqa: E402


class _MockCursor:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self):
        return copy.deepcopy(self._rows[0]) if self._rows else None

    def fetchall(self):
        return copy.deepcopy(self._rows)


class _InMemoryStore:
    def __init__(self) -> None:
        self.products: list[dict] = []
        self.customers: list[dict] = []
        self.orders: list[dict] = []
        self.order_items: list[dict] = []
        self.settings: dict[str, str] = {}
        self.seq = {"products": 0, "customers": 0, "orders": 0, "order_items": 0}


class _MockPgConn:
    """In-memory PostgreSQL double implementing the exact queries used by FreshMart."""

    def __init__(self, store: _InMemoryStore) -> None:
        self.store = store

    def executescript(self, sql: str) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None

    def executemany(self, sql: str, seq_of_params) -> None:
        for params in seq_of_params:
            self.execute(sql, params)

    def insert_returning_id(self, sql: str, params: tuple = ()) -> int:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        return int(row["id"])

    def execute(self, sql: str, params: tuple = ()) -> _MockCursor:
        norm = " ".join(sql.split())

        if norm.startswith("SELECT to_regclass('public.settings')"):
            has = "settings" if self.store.settings else None
            has_p = "products" if self.store.products else None
            return _MockCursor([{"s": has, "p": has_p}])

        if norm.startswith("SELECT 1 AS ok FROM settings WHERE key = 'store_is_open'"):
            return _MockCursor([{"ok": 1}] if "store_is_open" in self.store.settings else [])

        if norm.startswith("SELECT COUNT(*) AS cnt FROM products"):
            return _MockCursor([{"cnt": len(self.store.products)}])

        if norm.startswith("INSERT INTO products"):
            self.store.seq["products"] += 1
            pid = self.store.seq["products"]
            name, cat, desc, price, unit, stock, img, badge, active, feat, c_at, u_at = params
            row = {
                "id": pid,
                "name": name,
                "category": cat,
                "description": desc,
                "price_paise": price,
                "unit": unit,
                "stock": stock,
                "image_url": img,
                "badge": badge,
                "is_active": active,
                "featured": feat,
                "created_at": c_at,
                "updated_at": u_at,
            }
            self.store.products.append(row)
            return _MockCursor([{"id": pid}])

        if norm.startswith("INSERT INTO settings"):
            k, v = params
            if "DO NOTHING" in norm:
                self.store.settings.setdefault(k, v)
            else:
                self.store.settings[k] = v
            return _MockCursor()

        if norm == "SELECT key, value FROM settings":
            return _MockCursor([{"key": k, "value": v} for k, v in self.store.settings.items()])

        if norm.startswith("SELECT * FROM products WHERE is_active = 1"):
            rows = [p for p in self.store.products if p["is_active"] == 1]
            rows.sort(key=lambda r: (-r["featured"], r["id"]))
            return _MockCursor(rows)

        if norm.startswith("SELECT * FROM products ORDER BY id DESC"):
            return _MockCursor(sorted(self.store.products, key=lambda r: -r["id"]))

        if norm.startswith("SELECT * FROM products WHERE id IN"):
            ids = set(params)
            return _MockCursor([p for p in self.store.products if p["id"] in ids])

        if norm.startswith("SELECT * FROM products WHERE id = %s") or norm.startswith("SELECT stock FROM products WHERE id = %s"):
            pid = params[0]
            return _MockCursor([p for p in self.store.products if p["id"] == pid])

        if norm.startswith("UPDATE products SET stock = stock - %s"):
            qty, now, pid, req_qty = params
            for p in self.store.products:
                if p["id"] == pid and p["is_active"] == 1 and p["stock"] >= req_qty:
                    p["stock"] -= qty
                    p["updated_at"] = now
                    return _MockCursor([{"stock": p["stock"]}])
            return _MockCursor([])

        if norm.startswith("UPDATE products SET stock = stock + %s"):
            qty, now, pid = params
            for p in self.store.products:
                if p["id"] == pid:
                    p["stock"] += qty
                    p["updated_at"] = now
            return _MockCursor()

        if norm.startswith("SELECT * FROM customers WHERE phone = %s"):
            return _MockCursor([c for c in self.store.customers if c["phone"] == params[0]])

        if norm.startswith("SELECT * FROM customers WHERE id = %s"):
            return _MockCursor([c for c in self.store.customers if c["id"] == params[0]])

        if norm.startswith("SELECT COUNT(*) AS cnt FROM customers WHERE reward_available = 1"):
            return _MockCursor([{"cnt": sum(1 for c in self.store.customers if c["reward_available"] == 1)}])

        if norm.startswith("SELECT COUNT(*) AS cnt FROM customers"):
            return _MockCursor([{"cnt": len(self.store.customers)}])

        if norm.startswith("INSERT INTO customers"):
            self.store.seq["customers"] += 1
            cid = self.store.seq["customers"]
            phone, name, addr, c_at, u_at = params
            self.store.customers.append(
                {
                    "id": cid,
                    "phone": phone,
                    "name": name,
                    "address": addr,
                    "stamps_count": 0,
                    "total_orders": 0,
                    "reward_available": 0,
                    "created_at": c_at,
                    "updated_at": u_at,
                }
            )
            return _MockCursor([{"id": cid}])

        if norm.startswith("UPDATE customers SET stamps_count = %s, reward_available = %s, total_orders = total_orders + 1"):
            stamps, reward, name, addr, now, cid = params
            for c in self.store.customers:
                if c["id"] == cid:
                    c["stamps_count"] = stamps
                    c["reward_available"] = reward
                    c["total_orders"] += 1
                    c["name"] = name
                    c["address"] = addr
                    c["updated_at"] = now
            return _MockCursor()

        if norm.startswith("UPDATE customers SET stamps_count = %s, reward_available = %s, total_orders = GREATEST"):
            stamps, reward, now, cid = params
            for c in self.store.customers:
                if c["id"] == cid:
                    c["stamps_count"] = stamps
                    c["reward_available"] = reward
                    c["total_orders"] = max(0, c["total_orders"] - 1)
                    c["updated_at"] = now
            return _MockCursor()

        if norm.startswith("UPDATE customers SET name = %s, address = %s"):
            name, addr, now, cid = params
            for c in self.store.customers:
                if c["id"] == cid:
                    c["name"] = name
                    c["address"] = addr
                    c["updated_at"] = now
            return _MockCursor()

        if norm.startswith("SELECT COALESCE(MAX(id), 0) AS m FROM orders"):
            m = max((o["id"] for o in self.store.orders), default=0)
            return _MockCursor([{"m": m}])

        if norm.startswith("INSERT INTO orders"):
            self.store.seq["orders"] += 1
            oid = self.store.seq["orders"]
            (
                order_code, cust_id, cname, cphone, caddr, note, pmethod, pstatus, rzp_oid,
                sub, disc, dfee, total, disc_app, c_at, u_at
            ) = params
            self.store.orders.append(
                {
                    "id": oid,
                    "order_code": order_code,
                    "customer_id": cust_id,
                    "customer_name": cname,
                    "customer_phone": cphone,
                    "customer_address": caddr,
                    "special_note": note,
                    "payment_method": pmethod,
                    "payment_status": pstatus,
                    "razorpay_order_id": rzp_oid,
                    "razorpay_payment_id": "",
                    "razorpay_signature": "",
                    "subtotal_paise": sub,
                    "discount_paise": disc,
                    "delivery_fee_paise": dfee,
                    "total_paise": total,
                    "discount_applied": disc_app,
                    "stamp_earned": 0,
                    "order_status": "placed",
                    "printed_at": "",
                    "created_at": c_at,
                    "updated_at": u_at,
                }
            )
            return _MockCursor([{"id": oid}])

        if norm.startswith("INSERT INTO order_items"):
            self.store.seq["order_items"] += 1
            oi_id = self.store.seq["order_items"]
            oid, pid, pname, unit, qty, uprice, ltotal = params
            self.store.order_items.append(
                {
                    "id": oi_id,
                    "order_id": oid,
                    "product_id": pid,
                    "product_name": pname,
                    "unit": unit,
                    "quantity": qty,
                    "unit_price_paise": uprice,
                    "line_total_paise": ltotal,
                }
            )
            return _MockCursor([{"id": oi_id}])

        if norm.startswith("UPDATE orders SET stamp_earned = %s"):
            se, now, oid = params
            for o in self.store.orders:
                if o["id"] == oid:
                    o["stamp_earned"] = se
                    o["updated_at"] = now
            return _MockCursor()

        if norm.startswith("UPDATE orders SET payment_status = 'paid'"):
            rzp_pid, rzp_sig, now, oid = params
            for o in self.store.orders:
                if o["id"] == oid:
                    o["payment_status"] = "paid"
                    o["razorpay_payment_id"] = rzp_pid
                    o["razorpay_signature"] = rzp_sig
                    o["updated_at"] = now
            return _MockCursor()

        if norm.startswith("UPDATE orders SET order_status = %s"):
            st, pstatus, now, oid = params
            for o in self.store.orders:
                if o["id"] == oid:
                    o["order_status"] = st
                    o["payment_status"] = pstatus
                    o["updated_at"] = now
            return _MockCursor()

        if norm.startswith("UPDATE orders SET printed_at = %s"):
            now1, now2, oid = params
            for o in self.store.orders:
                if o["id"] == oid:
                    o["printed_at"] = now1
                    o["updated_at"] = now2
            return _MockCursor()

        if norm.startswith("SELECT order_code, order_status, payment_method"):
            rows = [
                o for o in self.store.orders
                if o["order_status"] in ("placed", "preparing", "out_for_delivery")
                and o["payment_status"] not in ("pending", "failed")
            ]
            rows.sort(key=lambda r: -r["id"])
            return _MockCursor(rows[:20])

        if norm.startswith("SELECT * FROM orders"):
            rows = list(self.store.orders)
            p_idx = 0
            if "WHERE customer_phone = %s AND payment_status != 'failed'" in norm:
                phone = params[0]
                rows = [o for o in rows if o["customer_phone"] == phone and o["payment_status"] != "failed"]
                p_idx = 1
            elif "WHERE customer_phone = %s AND UPPER(order_code) = %s" in norm:
                phone, code = params[0], params[1]
                rows = [o for o in rows if o["customer_phone"] == phone and o["order_code"].upper() == code]
                p_idx = 2
            elif "WHERE id = %s" in norm:
                oid = params[0]
                rows = [o for o in rows if o["id"] == oid]
                p_idx = 1
            elif "WHERE payment_status != 'pending' AND payment_status != 'failed'" in norm:
                rows = [o for o in rows if o["payment_status"] not in ("pending", "failed")]
            limit = int(params[p_idx]) if p_idx < len(params) else 100
            rows.sort(key=lambda r: -r["id"])
            return _MockCursor(rows[:limit])

        if norm.startswith("SELECT * FROM order_items WHERE order_id IN"):
            oids = set(params)
            return _MockCursor([i for i in self.store.order_items if i["order_id"] in oids])

        if norm.startswith("SELECT * FROM order_items WHERE order_id = %s"):
            return _MockCursor([i for i in self.store.order_items if i["order_id"] == params[0]])

        raise AssertionError(f"Unhandled SQL in mock: {norm}")


class FreshMartTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = _InMemoryStore()
        db_module._INITIALIZED = False
        db_module.DEFAULT_SETTINGS["razorpay_key_id"] = ""
        db_module.DEFAULT_SETTINGS["razorpay_key_secret"] = ""
        os.environ["FRESHMART_LOCAL_ADMIN"] = "1"
        self.patch_db = patch.object(db_module, "get_connection", side_effect=lambda: _MockPgConn(self.store))
        self.patch_app = patch.object(app_module, "get_connection", side_effect=lambda: _MockPgConn(self.store))
        self.patch_db.start()
        self.patch_app.start()

        self.client = app_module.app.test_client()
        boot = self.client.get("/api/store/bootstrap").get_json()
        self.csrf = boot["csrf_token"]
        self.products = boot["products"]

    def tearDown(self) -> None:
        os.environ.pop("FRESHMART_LOCAL_ADMIN", None)
        self.patch_db.stop()
        self.patch_app.stop()

    def headers(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf}

    def test_pages_and_security_headers(self) -> None:
        for path in ("/", "/admin", "/display"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, f"{path} failed")
            self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")
            self.assertIn("default-src 'self'", resp.headers.get("Content-Security-Policy", ""))
            self.assertIn("viewport-fit=cover", resp.get_data(as_text=True))

    def test_csrf_enforced(self) -> None:
        resp = self.client.post("/api/customer/profile", json={"phone": "9876543210"})
        self.assertEqual(resp.status_code, 403)

    def test_five_order_stamp_card_and_razorpay_cod_flows(self) -> None:
        phone = "9876501234"
        apple = self.products[0]
        banana = self.products[1]

        for idx in range(1, 5):
            res = self.client.post(
                "/api/orders/checkout",
                headers=self.headers(),
                json={
                    "customer_name": "Riya Patel",
                    "customer_phone": phone,
                    "customer_address": "12 Oak Street",
                    "special_note": f"Order note #{idx}",
                    "payment_method": "cod",
                    "use_stamp_reward": True,
                    "items": [{"product_id": apple["id"], "quantity": 1}],
                },
            )
            self.assertEqual(res.status_code, 200)
            body = res.get_json()
            self.assertEqual(body["order"]["discount_paise"], 0)
            self.assertEqual(body["customer"]["stamps_count"], idx)
            self.assertFalse(body["customer"]["reward_available"])

        rzp_init = self.client.post(
            "/api/orders/checkout",
            headers=self.headers(),
            json={
                "customer_name": "Riya Patel",
                "customer_phone": phone,
                "customer_address": "12 Oak Street",
                "special_note": "Ripe bananas please",
                "payment_method": "razorpay",
                "use_stamp_reward": False,
                "items": [{"product_id": banana["id"], "quantity": 2}],
            },
        )
        self.assertEqual(rzp_init.status_code, 200)
        init_body = rzp_init.get_json()

        bad_verify = self.client.post(
            "/api/orders/verify-payment",
            headers=self.headers(),
            json={
                "order_id": init_body["order_id"],
                "razorpay_order_id": init_body["razorpay_order_id"],
                "demo_token": "tampered_token",
            },
        )
        self.assertEqual(bad_verify.status_code, 403)

        ok_verify = self.client.post(
            "/api/orders/verify-payment",
            headers=self.headers(),
            json={
                "order_id": init_body["order_id"],
                "razorpay_order_id": init_body["razorpay_order_id"],
                "demo_token": init_body["demo_token"],
            },
        )
        self.assertEqual(ok_verify.status_code, 200)
        v_body = ok_verify.get_json()
        self.assertEqual(v_body["order"]["payment_status"], "paid")
        self.assertEqual(v_body["customer"]["stamps_count"], 5)
        self.assertTrue(v_body["customer"]["reward_available"])

        sixth = self.client.post(
            "/api/orders/checkout",
            headers=self.headers(),
            json={
                "customer_name": "Riya Patel",
                "customer_phone": phone,
                "customer_address": "12 Oak Street",
                "special_note": "Ring bell once",
                "payment_method": "cod",
                "use_stamp_reward": True,
                "items": [{"product_id": apple["id"], "quantity": 2}],
            },
        )
        self.assertEqual(sixth.status_code, 200)
        sixth_body = sixth.get_json()
        expected_subtotal = apple["price_paise"] * 2
        self.assertEqual(sixth_body["order"]["discount_paise"], round(expected_subtotal * 0.10))
        self.assertTrue(sixth_body["order"]["discount_applied"])
        self.assertEqual(sixth_body["customer"]["stamps_count"], 0)
        self.assertFalse(sixth_body["customer"]["reward_available"])

        order_id = sixth_body["order"]["id"]
        status_resp = self.client.patch(
            f"/api/admin/orders/{order_id}/status",
            headers=self.headers(),
            json={"order_status": "out_for_delivery"},
        )
        self.assertEqual(status_resp.status_code, 200)
        self.assertEqual(status_resp.get_json()["order"]["order_status"], "out_for_delivery")

        print_resp = self.client.post(
            f"/api/admin/orders/{order_id}/mark-printed",
            headers=self.headers(),
            json={},
        )
        self.assertEqual(print_resp.status_code, 200)
        self.assertTrue(bool(print_resp.get_json()["order"]["printed_at"]))

        disp = self.client.get("/api/display/data").get_json()
        self.assertTrue(len(disp["live_orders"]) >= 1)
        self.assertNotIn("customer_phone", disp["live_orders"][0])
        self.assertNotIn("customer_address", disp["live_orders"][0])

    def test_vercel_entrypoint_and_no_sqlite_dependency(self) -> None:
        from api.index import app as vercel_app

        self.assertIsNotNone(vercel_app)
        vc = vercel_app.test_client()

        # Verify trailing slashes, aliases, and Vercel rewritten /api/index paths never 404
        for path in ("/admin/", "/display/", "/api/index", "/index.html", "/customer"):
            self.assertEqual(vc.get(path).status_code, 200, f"{path} returned unexpected status")

        # Verify Vercel X-Vercel-Original-Path middleware restoration
        admin_via_rewrite = vc.get("/api/index", headers={"X-Vercel-Original-Path": "/admin"})
        self.assertEqual(admin_via_rewrite.status_code, 200)
        self.assertIn("Counter Terminal", admin_via_rewrite.get_data(as_text=True))

        self.assertEqual(vc.get("/favicon.ico").status_code, 204)
        self.assertEqual(vc.get("/api/does-not-exist").status_code, 404)

        # Verify Admin website & APIs are completely blocked (404) on the public internet
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRESHMART_LOCAL_ADMIN", None)
            self.assertEqual(vc.get("/admin").status_code, 404)
            self.assertEqual(vc.get("/admin/").status_code, 404)
            self.assertEqual(vc.get("/api/admin/bootstrap").status_code, 404)
            self.assertEqual(vc.get("/api/admin/printers").status_code, 404)
            self.assertEqual(vc.get("/").status_code, 200)

        health = self.client.get("/api/health").get_json()
        self.assertEqual(health["db_backend"], "supabase-postgres")

        # Verify db.py and app.py have no sqlite3 references
        for fname in ("db.py", "app.py"):
            with open(fname, "r", encoding="utf-8") as fh:
                content = fh.read()
                self.assertIsNone(re.search(r"\bsqlite3\b", content), f"sqlite3 found in {fname}")

    def test_store_open_closed_switch(self) -> None:
        apple = self.products[0]
        # Turn shop OFF
        off_resp = self.client.patch(
            "/api/admin/settings",
            headers=self.headers(),
            json={"store_is_open": False, "store_closed_message": "Closed from 10 PM to 7 AM"},
        )
        self.assertEqual(off_resp.status_code, 200)
        self.assertFalse(off_resp.get_json()["settings"]["store_is_open"])

        # Customer checkout must be rejected with 403
        blocked = self.client.post(
            "/api/orders/checkout",
            headers=self.headers(),
            json={
                "customer_name": "Night Shopper",
                "customer_phone": "9876543210",
                "customer_address": "12 Oak St",
                "payment_method": "cod",
                "items": [{"product_id": apple["id"], "quantity": 1}],
            },
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("Closed from 10 PM to 7 AM", blocked.get_json()["error"])

        # Storefront & Display reflect closed state
        self.assertFalse(self.client.get("/api/store/bootstrap").get_json()["settings"]["store_is_open"])
        self.assertFalse(self.client.get("/api/display/data").get_json()["shop"]["store_is_open"])

        # Turn shop back ON
        on_resp = self.client.patch(
            "/api/admin/settings",
            headers=self.headers(),
            json={"store_is_open": True},
        )
        self.assertEqual(on_resp.status_code, 200)
        self.assertTrue(on_resp.get_json()["settings"]["store_is_open"])

        ok_order = self.client.post(
            "/api/orders/checkout",
            headers=self.headers(),
            json={
                "customer_name": "Morning Shopper",
                "customer_phone": "9876543210",
                "customer_address": "12 Oak St",
                "payment_method": "cod",
                "items": [{"product_id": apple["id"], "quantity": 1}],
            },
        )
        self.assertEqual(ok_order.status_code, 200)


if __name__ == "__main__":
    unittest.main()
