"""FreshMart Grocery POS & Online Ordering Web Application."""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

import requests
import psycopg
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request, session, stream_with_context

load_dotenv()

import db as db_module  # noqa: E402
from db import db_transaction, get_connection, init_db, utc_now_iso  # noqa: E402
import printer_service  # noqa: E402
from security import (  # noqa: E402
    apply_security_headers,
    get_client_ip,
    get_csrf_token,
    hash_pin,
    load_or_create_secret_key,
    normalize_phone,
    rate_limit_error,
    rate_limiter,
    sanitize_text,
    sign_demo_payment_token,
    verify_csrf,
    verify_demo_payment_token,
    verify_pin,
    verify_razorpay_signature,
)

IS_SERVERLESS = bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))
BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def is_local_admin_enabled() -> bool:
    """Admin terminal is only exposed inside the local shopkeeper desktop app."""
    return os.environ.get("FRESHMART_LOCAL_ADMIN") == "1"

app = Flask(
    __name__,
    static_folder=os.path.join(BASE_DIR, "static"),
    template_folder=os.path.join(BASE_DIR, "templates"),
)
app.url_map.strict_slashes = False
app.config["SECRET_KEY"] = load_or_create_secret_key()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("VERCEL"))


def format_db_error(exc: Exception) -> str:
    """Return a safe, actionable message for Postgres connection errors."""
    msg = str(exc)
    if "supabase.co" in msg and ("resolve host" in msg or "getaddrinfo" in msg or "Network is unreachable" in msg):
        return (
            "Cannot reach Supabase Direct host (db.*.supabase.co is IPv6-only). "
            "In Supabase -> Connect, switch to 'Transaction pooler' (port 6543, *.pooler.supabase.com) "
            "and update DATABASE_URL."
        )
    return f"Database connection failed: {msg}"


@app.before_request
def ensure_db_ready():
    if request.path == "/admin" or request.path.startswith("/admin/") or request.path.startswith("/api/admin/"):
        if not is_local_admin_enabled():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Not found."}), 404
            return ("Not Found", 404)
    if (
        request.path.startswith("/api/")
        and request.path not in ("/api/health", "/api/admin/connection", "/api/admin/printers")
        and not db_module._INITIALIZED
    ):
        init_db()


@app.errorhandler(psycopg.OperationalError)
def handle_pg_error(exc: psycopg.OperationalError):
    return jsonify({"error": format_db_error(exc)}), 503


@app.errorhandler(RuntimeError)
def handle_runtime_error(exc: RuntimeError):
    if "DATABASE_URL" in str(exc):
        return jsonify({"error": str(exc)}), 503
    raise exc

ORDER_STATUSES = ("placed", "preparing", "out_for_delivery", "delivered", "cancelled")
CATEGORIES = ("Fruits", "Vegetables", "Dairy", "Bakery", "Pantry", "Beverages")


class EventBroker:
    """Thread-safe pub/sub broker for Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[queue.Queue[str]]] = {
            "admin": set(),
            "display": set(),
            "store": set(),
        }
        self._customer_subs: dict[str, set[queue.Queue[str]]] = {}

    def subscribe(self, channel: str, customer_phone: str = "") -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=100)
        with self._lock:
            if channel == "customer" and customer_phone:
                self._customer_subs.setdefault(customer_phone, set()).add(q)
            else:
                self._subscribers.setdefault(channel, set()).add(q)
        return q

    def unsubscribe(self, channel: str, q: queue.Queue[str], customer_phone: str = "") -> None:
        with self._lock:
            if channel == "customer" and customer_phone:
                bucket = self._customer_subs.get(customer_phone)
                if bucket:
                    bucket.discard(q)
                    if not bucket:
                        self._customer_subs.pop(customer_phone, None)
            else:
                bucket = self._subscribers.get(channel)
                if bucket:
                    bucket.discard(q)

    def publish(self, channel: str, event_name: str, data: dict[str, Any], customer_phone: str = "") -> None:
        payload = f"event: {event_name}\ndata: {json.dumps(data)}\n\n"
        with self._lock:
            if channel == "customer" and customer_phone:
                targets = list(self._customer_subs.get(customer_phone, ()))
            else:
                targets = list(self._subscribers.get(channel, ()))
        for q in targets:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass


broker = EventBroker()


def get_settings_map(conn) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {row["key"]: row["value"] for row in rows}


def public_settings(settings_map: dict[str, str]) -> dict[str, Any]:
    rzp_id = settings_map.get("razorpay_key_id", "").strip()
    rzp_secret = settings_map.get("razorpay_key_secret", "").strip()
    return {
        "shop_name": settings_map.get("shop_name", "FreshMart."),
        "shop_tagline": settings_map.get("shop_tagline", ""),
        "shop_address": settings_map.get("shop_address", ""),
        "shop_phone": settings_map.get("shop_phone", ""),
        "gst_number": settings_map.get("gst_number", ""),
        "currency_symbol": settings_map.get("currency_symbol", "₹"),
        "delivery_fee_paise": int(settings_map.get("delivery_fee_paise", "2500") or 0),
        "free_delivery_threshold_paise": int(settings_map.get("free_delivery_threshold_paise", "49900") or 0),
        "store_is_open": settings_map.get("store_is_open", "1") == "1",
        "store_closed_message": settings_map.get(
            "store_closed_message",
            "We are currently closed for the night. Please check back in the morning!",
        ),
        "razorpay_mode": "live" if (rzp_id and rzp_secret) else "demo",
        "razorpay_key_id": rzp_id if (rzp_id and rzp_secret) else "",
    }


def serialize_product(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "description": row["description"],
        "price_paise": row["price_paise"],
        "unit": row["unit"],
        "stock": row["stock"],
        "image_url": row["image_url"],
        "badge": row["badge"],
        "is_active": bool(row["is_active"]),
        "featured": bool(row["featured"]),
        "updated_at": row["updated_at"],
    }


def serialize_customer(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "phone": row["phone"],
        "name": row["name"],
        "address": row["address"],
        "stamps_count": row["stamps_count"],
        "total_orders": row["total_orders"],
        "reward_available": bool(row["reward_available"]),
    }


def fetch_orders_with_items(conn, where_clause: str = "", params: tuple[Any, ...] = (), limit: int = 100) -> list[dict[str, Any]]:
    sql = f"SELECT * FROM orders {where_clause} ORDER BY id DESC LIMIT %s"
    order_rows = conn.execute(sql, (*params, limit)).fetchall()
    if not order_rows:
        return []
    order_ids = [r["id"] for r in order_rows]
    placeholders = ",".join("%s" for _ in order_ids)
    item_rows = conn.execute(
        f"SELECT * FROM order_items WHERE order_id IN ({placeholders}) ORDER BY id ASC",
        tuple(order_ids),
    ).fetchall()
    items_by_order: dict[int, list[dict[str, Any]]] = {oid: [] for oid in order_ids}
    for item in item_rows:
        items_by_order[item["order_id"]].append(
            {
                "id": item["id"],
                "product_id": item["product_id"],
                "product_name": item["product_name"],
                "unit": item["unit"],
                "quantity": item["quantity"],
                "unit_price_paise": item["unit_price_paise"],
                "line_total_paise": item["line_total_paise"],
            }
        )

    result = []
    for o in order_rows:
        result.append(
            {
                "id": o["id"],
                "order_code": o["order_code"],
                "customer_id": o["customer_id"],
                "customer_name": o["customer_name"],
                "customer_phone": o["customer_phone"],
                "customer_address": o["customer_address"],
                "special_note": o["special_note"],
                "payment_method": o["payment_method"],
                "payment_status": o["payment_status"],
                "razorpay_order_id": o["razorpay_order_id"],
                "razorpay_payment_id": o["razorpay_payment_id"],
                "subtotal_paise": o["subtotal_paise"],
                "discount_paise": o["discount_paise"],
                "delivery_fee_paise": o["delivery_fee_paise"],
                "total_paise": o["total_paise"],
                "discount_applied": bool(o["discount_applied"]),
                "stamp_earned": bool(o["stamp_earned"]),
                "order_status": o["order_status"],
                "printed_at": o["printed_at"],
                "created_at": o["created_at"],
                "updated_at": o["updated_at"],
                "items": items_by_order.get(o["id"], []),
            }
        )
    return result


def get_display_snapshot(conn) -> dict[str, Any]:
    """Return public-safe live product stock & order progress board (no PII)."""
    settings_map = get_settings_map(conn)
    products = [
        serialize_product(r)
        for r in conn.execute(
            "SELECT * FROM products WHERE is_active = 1 ORDER BY featured DESC, category ASC, name ASC"
        ).fetchall()
    ]
    live_orders = conn.execute(
        """
        SELECT order_code, order_status, payment_method, created_at, updated_at
        FROM orders
        WHERE order_status IN ('placed', 'preparing', 'out_for_delivery')
          AND payment_status != 'pending'
          AND payment_status != 'failed'
        ORDER BY id DESC LIMIT 20
        """
    ).fetchall()
    return {
        "shop": public_settings(settings_map),
        "products": products,
        "live_orders": [
            {
                "order_code": r["order_code"],
                "order_status": r["order_status"],
                "payment_method": r["payment_method"],
                "created_at": r["created_at"],
            }
            for r in live_orders
        ],
    }


def admin_pin_required(settings_map: dict[str, str]) -> bool:
    return settings_map.get("admin_pin_enabled") == "1" and bool(settings_map.get("admin_pin_hash")) and not session.get("admin_unlocked")


def sse_stream(channel: str, customer_phone: str = "") -> Response:
    """Create a long-lived SSE response with heartbeats."""
    q = broker.subscribe(channel, customer_phone=customer_phone)

    @stream_with_context
    def generate():
        try:
            yield "event: connected\ndata: {\"ok\": true}\n\n"
            while True:
                try:
                    msg = q.get(timeout=20)
                    yield msg
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            broker.unsubscribe(channel, q, customer_phone=customer_phone)

    headers = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    return Response(generate(), mimetype="text/event-stream", headers=headers)


@app.after_request
def after_request_hook(response):
    return apply_security_headers(response)


def require_csrf_json():
    if not verify_csrf(request):
        return jsonify({"error": "Invalid or expired security token. Please refresh the page."}), 403
    return None


# -----------------------------
# Page Routes
# -----------------------------


@app.errorhandler(404)
def handle_not_found(_exc):
    if request.path.startswith("/api/"):
        return jsonify({"error": "API endpoint not found."}), 404
    get_csrf_token()
    return render_template("customer.html"), 200


@app.route("/")
@app.route("/index.html")
@app.route("/customer")
@app.route("/store")
@app.route("/api/index")
@app.route("/api/index.py")
def customer_page():
    get_csrf_token()
    return render_template("customer.html")


@app.route("/favicon.ico")
def favicon():
    return ("", 204)


@app.route("/admin")
def admin_page():
    get_csrf_token()
    return render_template("admin.html")


@app.route("/display")
def display_page():
    return render_template("display.html")


@app.route("/api/health")
def health_check():
    db_ok = True
    db_err = ""
    try:
        init_db()
    except Exception as exc:
        db_ok = False
        db_err = format_db_error(exc)
    return jsonify(
        {
            "status": "ok" if db_ok else "degraded",
            "db_connected": db_ok,
            "db_error": db_err or None,
            "time": utc_now_iso(),
            "db_backend": "supabase-postgres",
            "realtime_mode": "poll" if IS_SERVERLESS else "sse",
        }
    )


# -----------------------------
# Customer & Storefront APIs
# -----------------------------


@app.route("/api/store/bootstrap", methods=["GET"])
def store_bootstrap():
    conn = get_connection()
    try:
        settings_map = get_settings_map(conn)
        products = [
            serialize_product(r)
            for r in conn.execute(
                "SELECT * FROM products WHERE is_active = 1 ORDER BY featured DESC, id ASC"
            ).fetchall()
        ]
        customer_phone = session.get("customer_phone", "")
        customer_data = None
        orders = []
        if customer_phone:
            cust_row = conn.execute(
                "SELECT * FROM customers WHERE phone = %s", (customer_phone,)
            ).fetchone()
            if cust_row:
                customer_data = serialize_customer(cust_row)
            orders = fetch_orders_with_items(
                conn,
                where_clause="WHERE customer_phone = %s AND payment_status != 'failed'",
                params=(customer_phone,),
                limit=25,
            )

        # Also include any orders explicitly unlocked in this session via order_code + phone
        extra_codes = session.get("unlocked_order_codes", [])
        if extra_codes and not customer_phone:
            placeholders = ",".join("%s" for _ in extra_codes)
            orders = fetch_orders_with_items(
                conn,
                where_clause=f"WHERE order_code IN ({placeholders})",
                params=tuple(extra_codes),
                limit=20,
            )

        return jsonify(
            {
                "csrf_token": get_csrf_token(),
                "realtime_mode": "poll" if IS_SERVERLESS else "sse",
                "settings": public_settings(settings_map),
                "categories": list(CATEGORIES),
                "products": products,
                "customer": customer_data,
                "orders": orders,
            }
        )
    finally:
        conn.close()


@app.route("/api/customer/profile", methods=["POST"])
def upsert_customer_profile():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err
    if not rate_limiter.allow(get_client_ip(request), "cust_profile", limit=30, window_seconds=60):
        return rate_limit_error()

    data = request.get_json(silent=True) or {}
    phone = normalize_phone(data.get("phone"))
    if not phone:
        return jsonify({"error": "Please enter a valid 10-digit mobile number."}), 400

    name = sanitize_text(data.get("name"), 80)
    address = sanitize_text(data.get("address"), 240)
    now = utc_now_iso()

    with db_transaction() as conn:
        existing = conn.execute("SELECT * FROM customers WHERE phone = %s", (phone,)).fetchone()
        if existing:
            new_name = name or existing["name"]
            new_address = address or existing["address"]
            conn.execute(
                "UPDATE customers SET name = %s, address = %s, updated_at = %s WHERE id = %s",
                (new_name, new_address, now, existing["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO customers (phone, name, address, stamps_count, total_orders, reward_available, created_at, updated_at)
                VALUES (%s, %s, %s, 0, 0, 0, %s, %s)
                """,
                (phone, name, address, now, now),
            )
        cust = conn.execute("SELECT * FROM customers WHERE phone = %s", (phone,)).fetchone()
        orders = fetch_orders_with_items(
            conn,
            where_clause="WHERE customer_phone = %s AND payment_status != 'failed'",
            params=(phone,),
            limit=25,
        )

    session["customer_phone"] = phone
    return jsonify({"customer": serialize_customer(cust), "orders": orders})


@app.route("/api/customer/lookup-order", methods=["POST"])
def lookup_order():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err
    if not rate_limiter.allow(get_client_ip(request), "lookup", limit=15, window_seconds=60):
        return rate_limit_error()

    data = request.get_json(silent=True) or {}
    phone = normalize_phone(data.get("phone"))
    order_code = sanitize_text(data.get("order_code"), 24).upper()
    if not phone or not order_code:
        return jsonify({"error": "Enter both your phone number and Order ID (e.g. FM-1001)."}), 400

    conn = get_connection()
    try:
        orders = fetch_orders_with_items(
            conn,
            where_clause="WHERE customer_phone = %s AND UPPER(order_code) = %s",
            params=(phone, order_code),
            limit=1,
        )
        if not orders:
            return jsonify({"error": "No matching order found for that phone number and Order ID."}), 404
        cust = conn.execute("SELECT * FROM customers WHERE phone = %s", (phone,)).fetchone()
        session["customer_phone"] = phone
        all_orders = fetch_orders_with_items(
            conn,
            where_clause="WHERE customer_phone = %s AND payment_status != 'failed'",
            params=(phone,),
            limit=25,
        )
        return jsonify({"customer": serialize_customer(cust) if cust else None, "orders": all_orders})
    finally:
        conn.close()


@app.route("/api/customer/orders/stream")
def customer_orders_stream():
    phone = session.get("customer_phone", "")
    return sse_stream("customer", customer_phone=phone)


@app.route("/api/store/stream")
def store_stream():
    return sse_stream("store")


def apply_order_confirmation(conn, order_id: int, now: str) -> dict[str, Any]:
    """Deduct inventory, update customer stamp card, and return serialized order + customer."""
    order_row = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
    items = conn.execute("SELECT * FROM order_items WHERE order_id = %s", (order_id,)).fetchall()

    for item in items:
        updated_stock = conn.execute(
            """
            UPDATE products
            SET stock = stock - %s, updated_at = %s
            WHERE id = %s AND is_active = 1 AND stock >= %s
            RETURNING stock
            """,
            (item["quantity"], now, item["product_id"], item["quantity"]),
        ).fetchone()
        if not updated_stock:
            prod = conn.execute("SELECT stock FROM products WHERE id = %s", (item["product_id"],)).fetchone()
            avail = prod["stock"] if prod else 0
            raise ValueError(f"Insufficient stock for {item['product_name']} (available: {avail}).")

    cust = conn.execute("SELECT * FROM customers WHERE id = %s", (order_row["customer_id"],)).fetchone()
    discount_applied = bool(order_row["discount_applied"])
    stamps_count = cust["stamps_count"]
    reward_available = cust["reward_available"]
    stamp_earned = 0

    if discount_applied:
        # Redeeming the 10% reward resets the 5-stamp card for a fresh cycle.
        stamps_count = 0
        reward_available = 0
    else:
        if stamps_count < 5:
            stamps_count += 1
            stamp_earned = 1
        if stamps_count >= 5:
            stamps_count = 5
            reward_available = 1

    conn.execute(
        """
        UPDATE customers
        SET stamps_count = %s, reward_available = %s, total_orders = total_orders + 1,
            name = %s, address = %s, updated_at = %s
        WHERE id = %s
        """,
        (
            stamps_count,
            reward_available,
            order_row["customer_name"],
            order_row["customer_address"],
            now,
            cust["id"],
        ),
    )
    conn.execute(
        "UPDATE orders SET stamp_earned = %s, updated_at = %s WHERE id = %s",
        (stamp_earned, now, order_id),
    )

    updated_order = fetch_orders_with_items(conn, "WHERE id = %s", (order_id,), limit=1)[0]
    updated_customer = serialize_customer(
        conn.execute("SELECT * FROM customers WHERE id = %s", (cust["id"],)).fetchone()
    )
    return {"order": updated_order, "customer": updated_customer}


def broadcast_confirmed_order(conn, confirmed: dict[str, Any]) -> None:
    order = confirmed["order"]
    customer = confirmed["customer"]
    display_snap = get_display_snapshot(conn)
    broker.publish("admin", "new_order", {"order": order})
    broker.publish("display", "snapshot", display_snap)
    broker.publish("store", "stock_updated", {"products": display_snap["products"]})
    broker.publish(
        "customer",
        "order_updated",
        {"order": order, "customer": customer},
        customer_phone=order["customer_phone"],
    )


@app.route("/api/orders/checkout", methods=["POST"])
def checkout_order():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err
    if not rate_limiter.allow(get_client_ip(request), "checkout", limit=20, window_seconds=60):
        return rate_limit_error()

    data = request.get_json(silent=True) or {}
    customer_name = sanitize_text(data.get("customer_name"), 80)
    customer_phone = normalize_phone(data.get("customer_phone"))
    customer_address = sanitize_text(data.get("customer_address"), 240)
    special_note = sanitize_text(data.get("special_note"), 280)
    payment_method = sanitize_text(data.get("payment_method"), 20).lower()
    use_stamp_reward = bool(data.get("use_stamp_reward", False))
    raw_items = data.get("items") or []

    if not customer_name:
        return jsonify({"error": "Please enter your name."}), 400
    if not customer_phone:
        return jsonify({"error": "Please enter a valid 10-digit mobile number."}), 400
    if not customer_address:
        return jsonify({"error": "Please enter your delivery address."}), 400
    if payment_method not in ("razorpay", "cod"):
        return jsonify({"error": "Invalid payment method selected."}), 400
    if not isinstance(raw_items, list) or len(raw_items) == 0 or len(raw_items) > 50:
        return jsonify({"error": "Your cart is empty."}), 400

    # Aggregate quantities by product_id safely
    cart_qty: dict[int, int] = {}
    for entry in raw_items:
        try:
            pid = int(entry.get("product_id"))
            qty = int(entry.get("quantity"))
        except (TypeError, ValueError, AttributeError):
            return jsonify({"error": "Invalid item in cart."}), 400
        if pid <= 0 or qty < 1 or qty > 99:
            return jsonify({"error": "Item quantity must be between 1 and 99."}), 400
        cart_qty[pid] = cart_qty.get(pid, 0) + qty

    now = utc_now_iso()

    try:
        with db_transaction() as conn:
            settings_map = get_settings_map(conn)
            if settings_map.get("store_is_open", "1") != "1":
                closed_msg = settings_map.get("store_closed_message") or "Shop is currently closed and not accepting orders."
                return jsonify({"error": closed_msg}), 403
            cust = conn.execute("SELECT * FROM customers WHERE phone = %s", (customer_phone,)).fetchone()
            if not cust:
                conn.execute(
                    """
                    INSERT INTO customers (phone, name, address, stamps_count, total_orders, reward_available, created_at, updated_at)
                    VALUES (%s, %s, %s, 0, 0, 0, %s, %s)
                    """,
                    (customer_phone, customer_name, customer_address, now, now),
                )
                cust = conn.execute("SELECT * FROM customers WHERE phone = %s", (customer_phone,)).fetchone()

            # Load products authoritatively from DB
            placeholders = ",".join("%s" for _ in cart_qty)
            prod_rows = conn.execute(
                f"SELECT * FROM products WHERE id IN ({placeholders})",
                tuple(cart_qty.keys()),
            ).fetchall()
            prod_map = {r["id"]: r for r in prod_rows}

            line_items = []
            subtotal_paise = 0
            for pid, qty in cart_qty.items():
                prod = prod_map.get(pid)
                if not prod or not prod["is_active"]:
                    return jsonify({"error": "One of the selected products is no longer available."}), 400
                if prod["stock"] < qty:
                    return jsonify({"error": f"Only {prod['stock']} left for {prod['name']}."}), 400
                line_total = prod["price_paise"] * qty
                subtotal_paise += line_total
                line_items.append(
                    {
                        "product_id": pid,
                        "product_name": prod["name"],
                        "unit": prod["unit"],
                        "quantity": qty,
                        "unit_price_paise": prod["price_paise"],
                        "line_total_paise": line_total,
                    }
                )

            discount_applied = 1 if (use_stamp_reward and cust["reward_available"] == 1) else 0
            discount_paise = round(subtotal_paise * 0.10) if discount_applied else 0

            delivery_fee_cfg = int(settings_map.get("delivery_fee_paise", "2500") or 0)
            free_threshold = int(settings_map.get("free_delivery_threshold_paise", "49900") or 0)
            delivery_fee_paise = 0 if subtotal_paise >= free_threshold else delivery_fee_cfg
            total_paise = max(0, subtotal_paise - discount_paise + delivery_fee_paise)

            next_seq = (conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM orders").fetchone()["m"] or 0) + 1001
            order_code = f"FM-{next_seq}"

            razorpay_mode = "demo"
            razorpay_key_id = settings_map.get("razorpay_key_id", "").strip()
            razorpay_key_secret = settings_map.get("razorpay_key_secret", "").strip()
            razorpay_order_id = ""
            demo_token = ""

            if payment_method == "razorpay":
                if razorpay_key_id and razorpay_key_secret:
                    razorpay_mode = "live"
                    try:
                        resp = requests.post(
                            "https://api.razorpay.com/v1/orders",
                            auth=(razorpay_key_id, razorpay_key_secret),
                            json={
                                "amount": max(100, total_paise),
                                "currency": "INR",
                                "receipt": order_code,
                                "notes": {"customer_phone": customer_phone, "order_code": order_code},
                            },
                            timeout=10,
                        )
                    except requests.RequestException:
                        return jsonify({"error": "Could not reach Razorpay gateway. Please try again or use COD."}), 502
                    if resp.status_code >= 400:
                        return jsonify({"error": "Could not initiate Razorpay order. Check merchant keys or try COD."}), 502
                    razorpay_order_id = resp.json().get("id", "")
                    if not razorpay_order_id:
                        return jsonify({"error": "Invalid response from Razorpay."}), 502
                else:
                    razorpay_mode = "demo"
                    razorpay_order_id = f"demo_rzp_{order_code}_{uuid.uuid4().hex[:6]}"
                    demo_token = sign_demo_payment_token(
                        app.config["SECRET_KEY"], order_code, razorpay_order_id, total_paise
                    )

            initial_payment_status = "cod_pending" if payment_method == "cod" else "pending"
            order_id = conn.insert_returning_id(
                """
                INSERT INTO orders (
                    order_code, customer_id, customer_name, customer_phone, customer_address,
                    special_note, payment_method, payment_status, razorpay_order_id,
                    subtotal_paise, discount_paise, delivery_fee_paise, total_paise,
                    discount_applied, stamp_earned, order_status, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, 'placed', %s, %s)
                """,
                (
                    order_code,
                    cust["id"],
                    customer_name,
                    customer_phone,
                    customer_address,
                    special_note,
                    payment_method,
                    initial_payment_status,
                    razorpay_order_id,
                    subtotal_paise,
                    discount_paise,
                    delivery_fee_paise,
                    total_paise,
                    discount_applied,
                    now,
                    now,
                ),
            )
            conn.executemany(
                """
                INSERT INTO order_items
                    (order_id, product_id, product_name, unit, quantity, unit_price_paise, line_total_paise)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        order_id,
                        li["product_id"],
                        li["product_name"],
                        li["unit"],
                        li["quantity"],
                        li["unit_price_paise"],
                        li["line_total_paise"],
                    )
                    for li in line_items
                ],
            )

            session["customer_phone"] = customer_phone

            if payment_method == "cod":
                confirmed = apply_order_confirmation(conn, order_id, now)
                broadcast_confirmed_order(conn, confirmed)
                return jsonify(
                    {
                        "status": "confirmed",
                        "payment_method": "cod",
                        "order": confirmed["order"],
                        "customer": confirmed["customer"],
                    }
                )

            # Razorpay awaiting payment verification
            return jsonify(
                {
                    "status": "awaiting_payment",
                    "payment_method": "razorpay",
                    "razorpay_mode": razorpay_mode,
                    "razorpay_key_id": razorpay_key_id if razorpay_mode == "live" else "",
                    "razorpay_order_id": razorpay_order_id,
                    "demo_token": demo_token,
                    "order_id": order_id,
                    "order_code": order_code,
                    "amount_paise": total_paise,
                    "currency": "INR",
                    "prefill": {
                        "name": customer_name,
                        "contact": customer_phone,
                    },
                    "shop_name": settings_map.get("shop_name", "FreshMart."),
                }
            )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409


@app.route("/api/orders/verify-payment", methods=["POST"])
def verify_payment():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err
    if not rate_limiter.allow(get_client_ip(request), "verify_pay", limit=25, window_seconds=60):
        return rate_limit_error()

    data = request.get_json(silent=True) or {}
    order_id = data.get("order_id")
    rzp_order_id = sanitize_text(data.get("razorpay_order_id"), 120)
    rzp_payment_id = sanitize_text(data.get("razorpay_payment_id"), 120)
    rzp_signature = sanitize_text(data.get("razorpay_signature"), 200)
    demo_token = sanitize_text(data.get("demo_token"), 200)

    try:
        order_id_int = int(order_id)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid order reference."}), 400

    now = utc_now_iso()
    try:
        with db_transaction() as conn:
            order_row = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id_int,)).fetchone()
            if not order_row:
                return jsonify({"error": "Order not found."}), 404
            if order_row["payment_method"] != "razorpay":
                return jsonify({"error": "Order is not an online payment order."}), 400
            if order_row["payment_status"] == "paid":
                existing_order = fetch_orders_with_items(conn, "WHERE id = %s", (order_id_int,), limit=1)[0]
                cust = serialize_customer(
                    conn.execute("SELECT * FROM customers WHERE id = %s", (order_row["customer_id"],)).fetchone()
                )
                return jsonify({"status": "confirmed", "order": existing_order, "customer": cust})

            if order_row["razorpay_order_id"] != rzp_order_id:
                return jsonify({"error": "Payment order mismatch."}), 400

            settings_map = get_settings_map(conn)
            rzp_secret = settings_map.get("razorpay_key_secret", "").strip()

            if rzp_order_id.startswith("demo_rzp_"):
                if not verify_demo_payment_token(
                    app.config["SECRET_KEY"],
                    order_row["order_code"],
                    rzp_order_id,
                    order_row["total_paise"],
                    demo_token,
                ):
                    return jsonify({"error": "Invalid demo payment verification token."}), 403
                if not rzp_payment_id:
                    rzp_payment_id = f"pay_demo_{uuid.uuid4().hex[:10]}"
                rzp_signature = "demo_verified"
            else:
                if not verify_razorpay_signature(rzp_order_id, rzp_payment_id, rzp_signature, rzp_secret):
                    conn.execute(
                        "UPDATE orders SET payment_status = 'failed', updated_at = %s WHERE id = %s",
                        (now, order_id_int),
                    )
                    return jsonify({"error": "Razorpay signature verification failed."}), 403

            conn.execute(
                """
                UPDATE orders
                SET payment_status = 'paid', razorpay_payment_id = %s, razorpay_signature = %s, updated_at = %s
                WHERE id = %s
                """,
                (rzp_payment_id, rzp_signature, now, order_id_int),
            )
            confirmed = apply_order_confirmation(conn, order_id_int, now)
            broadcast_confirmed_order(conn, confirmed)
            return jsonify(
                {
                    "status": "confirmed",
                    "order": confirmed["order"],
                    "customer": confirmed["customer"],
                }
            )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409


# -----------------------------
# Separated Non-Login Admin APIs
# -----------------------------


@app.route("/api/admin/unlock", methods=["POST"])
def admin_unlock():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err
    if not rate_limiter.allow(get_client_ip(request), "admin_pin", limit=10, window_seconds=60):
        return rate_limit_error()

    data = request.get_json(silent=True) or {}
    pin = sanitize_text(data.get("pin"), 20)
    conn = get_connection()
    try:
        settings_map = get_settings_map(conn)
        if settings_map.get("admin_pin_enabled") != "1":
            session["admin_unlocked"] = True
            return jsonify({"unlocked": True})
        if verify_pin(pin, settings_map.get("admin_pin_hash", "")):
            session["admin_unlocked"] = True
            return jsonify({"unlocked": True})
        return jsonify({"error": "Incorrect PIN."}), 403
    finally:
        conn.close()


@app.route("/api/admin/bootstrap", methods=["GET"])
def admin_bootstrap():
    conn = get_connection()
    try:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"pin_required": True, "csrf_token": get_csrf_token()})

        orders = fetch_orders_with_items(
            conn,
            where_clause="WHERE payment_status != 'pending' AND payment_status != 'failed'",
            limit=120,
        )
        products = [
            serialize_product(r)
            for r in conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
        ]

        safe_settings = {
            **public_settings(settings_map),
            "auto_print_enabled": settings_map.get("auto_print_enabled", "1") == "1",
            "sound_enabled": settings_map.get("sound_enabled", "1") == "1",
            "admin_pin_enabled": settings_map.get("admin_pin_enabled", "0") == "1",
            "has_razorpay_keys": bool(
                settings_map.get("razorpay_key_id", "").strip()
                and settings_map.get("razorpay_key_secret", "").strip()
            ),
            "razorpay_key_id_raw": settings_map.get("razorpay_key_id", ""),
        }

        return jsonify(
            {
                "pin_required": False,
                "csrf_token": get_csrf_token(),
                "realtime_mode": "poll" if (IS_SERVERLESS or is_local_admin_enabled()) else "sse",
                "db_backend": "supabase-postgres",
                "desktop_mode": is_local_admin_enabled(),
                "printer_config": printer_service.load_desktop_config() if is_local_admin_enabled() else None,
                "settings": safe_settings,
                "categories": list(CATEGORIES),
                "orders": orders,
                "products": products,
            }
        )
    finally:
        conn.close()


@app.route("/api/admin/stream")
def admin_stream():
    conn = get_connection()
    try:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403
    finally:
        conn.close()
    return sse_stream("admin")


@app.route("/api/admin/orders/<int:order_id>/status", methods=["PATCH"])
def admin_update_order_status(order_id: int):
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    data = request.get_json(silent=True) or {}
    new_status = sanitize_text(data.get("order_status"), 30)
    mark_paid = data.get("mark_paid")
    if new_status not in ORDER_STATUSES:
        return jsonify({"error": "Invalid order status."}), 400

    now = utc_now_iso()
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403

        order_row = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
        if not order_row:
            return jsonify({"error": "Order not found."}), 404

        old_status = order_row["order_status"]
        payment_status = order_row["payment_status"]
        if mark_paid is True or (new_status == "delivered" and payment_status == "cod_pending"):
            payment_status = "paid"

        # If transitioning into cancelled for the first time, restore stock & stamp card cleanly
        if new_status == "cancelled" and old_status != "cancelled":
            items = conn.execute("SELECT * FROM order_items WHERE order_id = %s", (order_id,)).fetchall()
            for item in items:
                conn.execute(
                    "UPDATE products SET stock = stock + %s, updated_at = %s WHERE id = %s",
                    (item["quantity"], now, item["product_id"]),
                )
            cust = conn.execute("SELECT * FROM customers WHERE id = %s", (order_row["customer_id"],)).fetchone()
            if cust:
                stamps_count = cust["stamps_count"]
                reward_available = cust["reward_available"]
                if order_row["discount_applied"]:
                    stamps_count = 5
                    reward_available = 1
                elif order_row["stamp_earned"]:
                    stamps_count = max(0, stamps_count - 1)
                    if stamps_count < 5:
                        reward_available = 0
                conn.execute(
                    """
                    UPDATE customers
                    SET stamps_count = %s, reward_available = %s, total_orders = GREATEST(0, total_orders - 1), updated_at = %s
                    WHERE id = %s
                    """,
                    (stamps_count, reward_available, now, cust["id"]),
                )

        conn.execute(
            "UPDATE orders SET order_status = %s, payment_status = %s, updated_at = %s WHERE id = %s",
            (new_status, payment_status, now, order_id),
        )

        updated_order = fetch_orders_with_items(conn, "WHERE id = %s", (order_id,), limit=1)[0]
        cust_row = conn.execute("SELECT * FROM customers WHERE id = %s", (order_row["customer_id"],)).fetchone()
        display_snap = get_display_snapshot(conn)

        broker.publish("admin", "order_updated", {"order": updated_order})
        broker.publish("display", "snapshot", display_snap)
        broker.publish("store", "stock_updated", {"products": display_snap["products"]})
        broker.publish(
            "customer",
            "order_updated",
            {
                "order": updated_order,
                "customer": serialize_customer(cust_row) if cust_row else None,
            },
            customer_phone=updated_order["customer_phone"],
        )
        return jsonify({"order": updated_order})


@app.route("/api/admin/orders/<int:order_id>/mark-printed", methods=["POST"])
def admin_mark_printed(order_id: int):
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    now = utc_now_iso()
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403

        conn.execute("UPDATE orders SET printed_at = %s, updated_at = %s WHERE id = %s", (now, now, order_id))
        updated = fetch_orders_with_items(conn, "WHERE id = %s", (order_id,), limit=1)
        if not updated:
            return jsonify({"error": "Order not found."}), 404
        broker.publish("admin", "order_updated", {"order": updated[0]})
        return jsonify({"order": updated[0]})


@app.route("/api/admin/printers", methods=["GET"])
def admin_list_printers():
    cfg = printer_service.load_desktop_config()
    info = printer_service.list_windows_printers()
    return jsonify(
        {
            "default": info.get("default", ""),
            "printers": info.get("printers", []),
            "selected_printer": cfg.get("printer_name", ""),
            "print_mode": cfg.get("print_mode", "native_silent"),
            "error": info.get("error"),
        }
    )


@app.route("/api/admin/printer/config", methods=["POST"])
def admin_save_printer_config():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    data = request.get_json(silent=True) or {}
    printer_name = sanitize_text(data.get("printer_name"), 160)
    print_mode = sanitize_text(data.get("print_mode"), 30)
    if print_mode not in ("native_silent", "browser_dialog"):
        print_mode = "native_silent"
    saved = printer_service.save_desktop_config(
        {"printer_name": printer_name, "print_mode": print_mode}
    )
    return jsonify({"printer_name": saved["printer_name"], "print_mode": saved["print_mode"]})


@app.route("/api/admin/orders/<int:order_id>/print-native", methods=["POST"])
def admin_print_native(order_id: int):
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    now = utc_now_iso()
    cfg = printer_service.load_desktop_config()
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403
        orders = fetch_orders_with_items(conn, "WHERE id = %s", (order_id,), limit=1)
        if not orders:
            return jsonify({"error": "Order not found."}), 404
        order = orders[0]

        try:
            result = printer_service.print_receipt_native(
                order,
                public_settings(settings_map),
                printer_name=cfg.get("printer_name", ""),
            )
        except Exception as exc:
            return jsonify({"error": f"Printer error: {exc}"}), 400
        conn.execute("UPDATE orders SET printed_at = %s, updated_at = %s WHERE id = %s", (now, now, order_id))
        updated = fetch_orders_with_items(conn, "WHERE id = %s", (order_id,), limit=1)[0]
        return jsonify({"order": updated, "printer": result.get("printer", "")})


@app.route("/api/admin/printer/test", methods=["POST"])
def admin_printer_test():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    cfg = printer_service.load_desktop_config()
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        shop_pub = public_settings(settings_map)

    sample = {
        "order_code": "FM-TEST",
        "customer_name": "Counter Test Bill",
        "customer_phone": "9876543210",
        "customer_address": shop_pub.get("shop_address", "Shop Counter"),
        "special_note": "Printer service check",
        "payment_method": "cod",
        "subtotal_paise": 18000,
        "discount_paise": 0,
        "delivery_fee_paise": 0,
        "total_paise": 18000,
        "items": [{"quantity": 1, "product_name": "Honeycrisp Apples", "line_total_paise": 18000}],
    }
    try:
        res = printer_service.print_receipt_native(sample, shop_pub, printer_name=cfg.get("printer_name", ""))
        return jsonify({"ok": True, "printer": res.get("printer", "")})
    except Exception as exc:
        return jsonify({"error": f"Printer error: {exc}"}), 400


@app.route("/api/admin/connection", methods=["POST"])
def admin_update_connection():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    data = request.get_json(silent=True) or {}
    db_url = str(data.get("database_url") or "").strip()
    if not db_url.startswith(("postgresql://", "postgres://")):
        return jsonify({"error": "Enter a valid Supabase PostgreSQL URI (postgresql://...)."}), 400

    os.environ["DATABASE_URL"] = db_url
    db_module.close_pool()
    db_module._INITIALIZED = False
    try:
        init_db(force=True)
    except Exception as exc:
        return jsonify({"error": format_db_error(exc)}), 503

    printer_service.save_desktop_config({"database_url": db_url})
    return jsonify({"ok": True})


@app.route("/api/admin/products", methods=["POST"])
def admin_create_product():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    data = request.get_json(silent=True) or {}
    name = sanitize_text(data.get("name"), 80)
    category = sanitize_text(data.get("category"), 40)
    description = sanitize_text(data.get("description"), 200)
    unit = sanitize_text(data.get("unit"), 30) or "1 pc"
    badge = sanitize_text(data.get("badge"), 30)
    image_url = sanitize_text(data.get("image_url"), 250) or "/static/images/products/apples.svg"

    try:
        price_rupees = float(data.get("price_rupees", 0))
        price_paise = max(0, int(round(price_rupees * 100)))
        stock = max(0, int(data.get("stock", 0)))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid price or stock value."}), 400

    if not name or category not in CATEGORIES:
        return jsonify({"error": "Provide a valid product name and category."}), 400

    now = utc_now_iso()
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403

        new_prod_id = conn.insert_returning_id(
            """
            INSERT INTO products
                (name, category, description, price_paise, unit, stock, image_url, badge, is_active, featured, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                name,
                category,
                description,
                price_paise,
                unit,
                stock,
                image_url,
                badge,
                1 if data.get("is_active", True) else 0,
                1 if data.get("featured", False) else 0,
                now,
                now,
            ),
        )
        prod = serialize_product(
            conn.execute("SELECT * FROM products WHERE id = %s", (new_prod_id,)).fetchone()
        )
        display_snap = get_display_snapshot(conn)
        broker.publish("display", "snapshot", display_snap)
        broker.publish("store", "stock_updated", {"products": display_snap["products"]})
        broker.publish("admin", "product_updated", {"product": prod})
        return jsonify({"product": prod}), 201


@app.route("/api/admin/products/<int:product_id>", methods=["PATCH"])
def admin_update_product(product_id: int):
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    data = request.get_json(silent=True) or {}
    now = utc_now_iso()
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403

        existing = conn.execute("SELECT * FROM products WHERE id = %s", (product_id,)).fetchone()
        if not existing:
            return jsonify({"error": "Product not found."}), 404

        name = sanitize_text(data.get("name", existing["name"]), 80) or existing["name"]
        category = sanitize_text(data.get("category", existing["category"]), 40)
        if category not in CATEGORIES:
            category = existing["category"]
        description = sanitize_text(data.get("description", existing["description"]), 200)
        unit = sanitize_text(data.get("unit", existing["unit"]), 30) or existing["unit"]
        badge = sanitize_text(data.get("badge", existing["badge"]), 30)
        image_url = sanitize_text(data.get("image_url", existing["image_url"]), 250) or existing["image_url"]

        price_paise = existing["price_paise"]
        if "price_rupees" in data:
            try:
                price_paise = max(0, int(round(float(data["price_rupees"]) * 100)))
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid price."}), 400

        stock = existing["stock"]
        if "stock" in data:
            try:
                stock = max(0, int(data["stock"]))
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid stock."}), 400

        is_active = 1 if data.get("is_active", bool(existing["is_active"])) else 0
        featured = 1 if data.get("featured", bool(existing["featured"])) else 0

        conn.execute(
            """
            UPDATE products
            SET name = %s, category = %s, description = %s, price_paise = %s, unit = %s,
                stock = %s, image_url = %s, badge = %s, is_active = %s, featured = %s, updated_at = %s
            WHERE id = %s
            """,
            (name, category, description, price_paise, unit, stock, image_url, badge, is_active, featured, now, product_id),
        )
        prod = serialize_product(conn.execute("SELECT * FROM products WHERE id = %s", (product_id,)).fetchone())
        display_snap = get_display_snapshot(conn)
        broker.publish("display", "snapshot", display_snap)
        broker.publish("store", "stock_updated", {"products": display_snap["products"]})
        broker.publish("admin", "product_updated", {"product": prod})
        return jsonify({"product": prod})


@app.route("/api/admin/products/<int:product_id>", methods=["DELETE"])
def admin_delete_product(product_id: int):
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    now = utc_now_iso()
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403

        used = conn.execute(
            "SELECT COUNT(*) AS cnt FROM order_items WHERE product_id = %s", (product_id,)
        ).fetchone()["cnt"]
        if used > 0:
            # Soft-archive so historical order items & receipts remain intact
            conn.execute(
                "UPDATE products SET is_active = 0, updated_at = %s WHERE id = %s", (now, product_id)
            )
        else:
            conn.execute("DELETE FROM products WHERE id = %s", (product_id,))

        display_snap = get_display_snapshot(conn)
        broker.publish("display", "snapshot", display_snap)
        broker.publish("store", "stock_updated", {"products": display_snap["products"]})
        broker.publish("admin", "product_deleted", {"product_id": product_id})
        return jsonify({"ok": True, "archived": used > 0})


@app.route("/api/admin/settings", methods=["PATCH"])
def admin_update_settings():
    csrf_err = require_csrf_json()
    if csrf_err:
        return csrf_err

    data = request.get_json(silent=True) or {}
    with db_transaction() as conn:
        settings_map = get_settings_map(conn)
        if admin_pin_required(settings_map):
            return jsonify({"error": "PIN required"}), 403

        updates: dict[str, str] = {}
        for key, max_len in (
            ("shop_name", 60),
            ("shop_tagline", 100),
            ("shop_address", 180),
            ("shop_phone", 30),
            ("gst_number", 30),
            ("currency_symbol", 5),
            ("store_closed_message", 200),
        ):
            if key in data:
                val = sanitize_text(data[key], max_len)
                if val or key in ("shop_tagline", "gst_number", "store_closed_message"):
                    updates[key] = val

        for bool_key in ("auto_print_enabled", "sound_enabled", "store_is_open"):
            if bool_key in data:
                updates[bool_key] = "1" if data[bool_key] else "0"

        if "delivery_fee_rupees" in data:
            try:
                updates["delivery_fee_paise"] = str(max(0, int(round(float(data["delivery_fee_rupees"]) * 100))))
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid delivery fee."}), 400

        if "free_delivery_threshold_rupees" in data:
            try:
                updates["free_delivery_threshold_paise"] = str(
                    max(0, int(round(float(data["free_delivery_threshold_rupees"]) * 100)))
                )
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid free delivery threshold."}), 400

        if "razorpay_key_id" in data:
            updates["razorpay_key_id"] = sanitize_text(data["razorpay_key_id"], 80)
        if "razorpay_key_secret" in data and sanitize_text(data["razorpay_key_secret"], 120) not in ("", "••••"):
            updates["razorpay_key_secret"] = sanitize_text(data["razorpay_key_secret"], 120)

        if "admin_pin_enabled" in data:
            enabled = bool(data["admin_pin_enabled"])
            updates["admin_pin_enabled"] = "1" if enabled else "0"
            if enabled:
                new_pin = sanitize_text(data.get("admin_pin"), 20)
                if new_pin:
                    if len(new_pin) < 4:
                        return jsonify({"error": "PIN must be at least 4 characters."}), 400
                    updates["admin_pin_hash"] = hash_pin(new_pin)
                    session["admin_unlocked"] = True
                elif not settings_map.get("admin_pin_hash"):
                    return jsonify({"error": "Please enter a PIN (4+ digits) to enable PIN lock."}), 400

        if updates:
            conn.executemany(
                "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                list(updates.items()),
            )

        new_map = get_settings_map(conn)
        display_snap = get_display_snapshot(conn)
        broker.publish("display", "snapshot", display_snap)
        broker.publish("store", "settings_updated", {"settings": public_settings(new_map)})
        return jsonify(
            {
                "settings": {
                    **public_settings(new_map),
                    "auto_print_enabled": new_map.get("auto_print_enabled", "1") == "1",
                    "sound_enabled": new_map.get("sound_enabled", "1") == "1",
                    "admin_pin_enabled": new_map.get("admin_pin_enabled", "0") == "1",
                    "has_razorpay_keys": bool(
                        new_map.get("razorpay_key_id", "").strip()
                        and new_map.get("razorpay_key_secret", "").strip()
                    ),
                    "razorpay_key_id_raw": new_map.get("razorpay_key_id", ""),
                }
            }
        )


# -----------------------------
# Live Screen Display APIs
# -----------------------------


@app.route("/api/display/data", methods=["GET"])
def display_data():
    conn = get_connection()
    try:
        snap = get_display_snapshot(conn)
        snap["realtime_mode"] = "poll" if (IS_SERVERLESS or is_local_admin_enabled()) else "sse"
        return jsonify(snap)
    finally:
        conn.close()


@app.route("/api/display/stream")
def display_stream():
    return sse_stream("display")


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", "5050"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
