"""Supabase PostgreSQL database layer using psycopg v3 with lightweight connection pooling."""

from __future__ import annotations

import os
import queue
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator

import psycopg
from psycopg.rows import dict_row


def get_database_url() -> str:
    """Return the configured Supabase/PostgreSQL connection URI."""
    for env_name in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_PRISMA_URL", "SUPABASE_DB_URL"):
        val = os.environ.get(env_name, "").strip()
        if val:
            if val.startswith("postgres://"):
                val = "postgresql://" + val[len("postgres://") :]
            return val
    raise RuntimeError(
        "DATABASE_URL is not configured. Add your Supabase PostgreSQL Transaction Pooler URI "
        "to .env (local) or Vercel Environment Variables."
    )


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_POOL_MAX = 4
_POOL: queue.LifoQueue[psycopg.Connection[Any]] = queue.LifoQueue(maxsize=_POOL_MAX)
_POOL_URL: str = ""


def close_pool() -> None:
    """Drain and close any cached pooled PostgreSQL connections."""
    while True:
        try:
            raw = _POOL.get_nowait()
        except queue.Empty:
            break
        try:
            raw.close()
        except Exception:
            pass


def _open_raw_connection(db_url: str) -> psycopg.Connection[Any]:
    return psycopg.connect(
        db_url,
        row_factory=dict_row,
        connect_timeout=6,
        prepare_threshold=None,
    )


def _acquire_raw_connection() -> psycopg.Connection[Any]:
    global _POOL_URL
    db_url = get_database_url()
    if _POOL_URL and _POOL_URL != db_url:
        close_pool()
    _POOL_URL = db_url

    while True:
        try:
            raw = _POOL.get_nowait()
        except queue.Empty:
            return _open_raw_connection(db_url)
        try:
            if raw.closed or raw.broken:
                try:
                    raw.close()
                except Exception:
                    pass
                continue
            # Ensure clean transaction state without an extra round-trip
            if raw.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                raw.rollback()
            return raw
        except Exception:
            try:
                raw.close()
            except Exception:
                pass


def _release_raw_connection(raw: psycopg.Connection[Any], discard: bool = False) -> None:
    if discard or raw.closed or raw.broken:
        try:
            raw.close()
        except Exception:
            pass
        return
    try:
        if raw.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            raw.rollback()
        _POOL.put_nowait(raw)
    except Exception:
        try:
            raw.close()
        except Exception:
            pass


class PostgresConnection:
    """Thin wrapper over a pooled psycopg v3 connection."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn
        self._broken = False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> psycopg.Cursor[Any]:
        try:
            return self._conn.execute(sql, params)
        except (psycopg.OperationalError, psycopg.InterfaceError):
            self._broken = True
            raise

    def executemany(self, sql: str, seq_of_params: Iterable[tuple[Any, ...]]) -> None:
        try:
            with self._conn.cursor() as cur:
                cur.executemany(sql, list(seq_of_params))
        except (psycopg.OperationalError, psycopg.InterfaceError):
            self._broken = True
            raise

    def insert_returning_id(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        stmt = sql.rstrip().rstrip(";")
        if "RETURNING" not in stmt.upper():
            stmt += " RETURNING id"
        row = self.execute(stmt, params).fetchone()
        return int(row["id"])

    def executescript(self, sql: str) -> None:
        # Execute entire DDL script in one round-trip when supported, else per statement
        try:
            self._conn.execute(sql)
        except (psycopg.OperationalError, psycopg.InterfaceError):
            self._broken = True
            raise
        except psycopg.Error:
            self._conn.rollback()
            statements = [s.strip() for s in sql.split(";") if s.strip()]
            for stmt in statements:
                self._conn.execute(stmt)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        try:
            self._conn.rollback()
        except Exception:
            self._broken = True

    def close(self) -> None:
        _release_raw_connection(self._conn, discard=self._broken)


def get_connection() -> PostgresConnection:
    """Acquire a warm pooled PostgreSQL connection (reconnects automatically if stale)."""
    return PostgresConnection(_acquire_raw_connection())


@contextmanager
def db_transaction() -> Iterator[PostgresConnection]:
    """Context manager that commits on success and rolls back on exception."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price_paise INTEGER NOT NULL CHECK (price_paise >= 0),
    unit TEXT NOT NULL DEFAULT '1 pc',
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    image_url TEXT NOT NULL DEFAULT '',
    badge TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    featured INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    stamps_count INTEGER NOT NULL DEFAULT 0 CHECK (stamps_count >= 0 AND stamps_count <= 5),
    total_orders INTEGER NOT NULL DEFAULT 0 CHECK (total_orders >= 0),
    reward_available INTEGER NOT NULL DEFAULT 0 CHECK (reward_available IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    order_code TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    customer_name TEXT NOT NULL,
    customer_phone TEXT NOT NULL,
    customer_address TEXT NOT NULL,
    special_note TEXT NOT NULL DEFAULT '',
    payment_method TEXT NOT NULL CHECK (payment_method IN ('razorpay', 'cod')),
    payment_status TEXT NOT NULL CHECK (payment_status IN ('pending', 'paid', 'failed', 'cod_pending')),
    razorpay_order_id TEXT NOT NULL DEFAULT '',
    razorpay_payment_id TEXT NOT NULL DEFAULT '',
    razorpay_signature TEXT NOT NULL DEFAULT '',
    subtotal_paise INTEGER NOT NULL CHECK (subtotal_paise >= 0),
    discount_paise INTEGER NOT NULL DEFAULT 0 CHECK (discount_paise >= 0),
    delivery_fee_paise INTEGER NOT NULL DEFAULT 0 CHECK (delivery_fee_paise >= 0),
    total_paise INTEGER NOT NULL CHECK (total_paise >= 0),
    discount_applied INTEGER NOT NULL DEFAULT 0 CHECK (discount_applied IN (0, 1)),
    stamp_earned INTEGER NOT NULL DEFAULT 0 CHECK (stamp_earned IN (0, 1)),
    order_status TEXT NOT NULL CHECK (order_status IN ('placed', 'preparing', 'out_for_delivery', 'delivered', 'cancelled')),
    printed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_items (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_name TEXT NOT NULL,
    unit TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_paise INTEGER NOT NULL CHECK (unit_price_paise >= 0),
    line_total_paise INTEGER NOT NULL CHECK (line_total_paise >= 0)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_products_active_featured ON products(is_active, featured DESC, id ASC);
CREATE INDEX IF NOT EXISTS idx_orders_customer_id ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_customer_phone ON orders(customer_phone);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(order_status);
CREATE INDEX IF NOT EXISTS idx_orders_created_at ON orders(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON order_items(order_id);
"""

SEED_PRODUCTS = [
    ("Honeycrisp Apples", "Fruits", "Crisp orchard-fresh apples, hand-picked daily.", 18000, "1 kg", 42, "/static/images/products/apples.svg", "Fresh Harvest", 1, 1),
    ("Organic Cavendish Bananas", "Fruits", "Naturally ripened sweet yellow bananas.", 6500, "1 dozen", 58, "/static/images/products/bananas.svg", "Daily Staple", 1, 0),
    ("Hass Avocados", "Fruits", "Creamy ripe avocados ready for toast & salads.", 24000, "2 pcs", 24, "/static/images/products/avocado.svg", "Chef Pick", 1, 1),
    ("Vine-Ripened Tomatoes", "Vegetables", "Juicy red heirloom tomatoes from local farms.", 5500, "500 g", 65, "/static/images/products/tomatoes.svg", "Farm Direct", 1, 0),
    ("Baby Spinach Leaves", "Vegetables", "Triple-washed tender organic baby spinach.", 7500, "250 g", 34, "/static/images/products/spinach.svg", "Organic", 1, 0),
    ("A2 Farm Fresh Milk", "Dairy", "Pure glass-bottled whole A2 cow milk.", 9000, "1 L", 40, "/static/images/products/milk.svg", "Morning Batch", 1, 1),
    ("Greek Strained Yogurt", "Dairy", "Thick, creamy protein-rich plain yogurt.", 14500, "400 g", 28, "/static/images/products/yogurt.svg", "High Protein", 1, 0),
    ("Free-Range Brown Eggs", "Dairy", "Pasture-raised farm eggs with rich golden yolks.", 12000, "6 pcs", 36, "/static/images/products/eggs.svg", "Pasture Raised", 1, 1),
    ("Artisan Sourdough Loaf", "Bakery", "Slow-fermented 24-hour crusty country loaf.", 16000, "450 g", 18, "/static/images/products/bread.svg", "Baked Today", 1, 1),
    ("Cold-Pressed Olive Oil", "Pantry", "Extra virgin first-press Mediterranean olive oil.", 68000, "500 ml", 15, "/static/images/products/olive_oil.svg", "Premium", 1, 0),
    ("Aged Basmati Rice", "Pantry", "Long-grain aromatic Himalayan basmati rice.", 22000, "2 kg", 50, "/static/images/products/rice.svg", "Bestseller", 1, 0),
    ("Single-Origin Coffee Beans", "Beverages", "Medium-roast Arabica beans with cocoa notes.", 42000, "250 g", 22, "/static/images/products/coffee.svg", "Roaster Cut", 1, 1),
]

DEFAULT_SETTINGS = {
    "shop_name": "FreshMart.",
    "shop_tagline": "Neighborhood Organic & Daily Groceries",
    "shop_address": "42 Maple Avenue, Green Park",
    "shop_phone": "+91 98765 43210",
    "gst_number": "29ABCDE1234F1Z5",
    "currency_symbol": "₹",
    "delivery_fee_paise": "2500",
    "free_delivery_threshold_paise": "49900",
    "auto_print_enabled": "1",
    "sound_enabled": "1",
    "store_is_open": "1",
    "store_closed_message": "We are currently closed for the night. Please check back in the morning!",
    "razorpay_key_id": os.environ.get("RAZORPAY_KEY_ID", ""),
    "razorpay_key_secret": os.environ.get("RAZORPAY_KEY_SECRET", ""),
    "admin_pin_enabled": "0",
    "admin_pin_hash": "",
}

_INITIALIZED = False


def init_db(force: bool = False) -> None:
    """Fast schema check + one-time seed so cold starts don't waste 25+ round-trips."""
    global _INITIALIZED
    if _INITIALIZED and not force:
        return

    now = utc_now_iso()
    with db_transaction() as conn:
        # Fast-path check (1 round-trip instead of 28) if schema & seed already exist
        if not force:
            reg = conn.execute(
                "SELECT to_regclass('public.settings') AS s, to_regclass('public.products') AS p"
            ).fetchone()
            if reg and reg.get("s") and reg.get("p"):
                # Ensure any newly added default keys (e.g. store_is_open) exist in 1 batch
                has_open = conn.execute(
                    "SELECT 1 AS ok FROM settings WHERE key = 'store_is_open'"
                ).fetchone()
                if has_open:
                    _INITIALIZED = True
                    return
                conn.executemany(
                    "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                    list(DEFAULT_SETTINGS.items()),
                )
                _INITIALIZED = True
                return

        conn.executescript(SCHEMA_SQL)

        existing_products = conn.execute("SELECT COUNT(*) AS cnt FROM products").fetchone()["cnt"]
        if existing_products == 0:
            conn.executemany(
                """
                INSERT INTO products
                    (name, category, description, price_paise, unit, stock, image_url, badge, is_active, featured, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [(*row, now, now) for row in SEED_PRODUCTS],
            )

        conn.executemany(
            "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
            list(DEFAULT_SETTINGS.items()),
        )

    _INITIALIZED = True
