# FreshMart. — Grocery Storefront, Counter POS & Live Display

A mobile-friendly grocery shop web application built with **Python Flask**, **Supabase PostgreSQL (`psycopg`)**, and an Apple/iOS-inspired Bento UI, ready for **Vercel** deployment.

## Features
- **Customer Storefront (`/`)**: Frictionless non-login ordering, live search & category pills, iOS slide-over basket sheet, special notes per order, **Razorpay** online payment (live keys or free Sandbox Demo mode) and **Cash on Delivery (COD)**.
- **5-Order Stamp Card Game**: Earn 1 stamp per confirmed order; completing 5 orders unlocks a **10% OFF** reward applied at checkout.
- **Separated Non-Login Admin POS (`/admin`)**: Real-time incoming order feed, **Auto-Print thermal 80mm / A4 bill queue**, order status progression (`Placed` → `Preparing` → `Out for Delivery` → `Delivered`), product/stock CRUD, and shop settings.
- **Live Counter Screen (`/display`)**: Real-time product availability & active order status board (zero customer PII exposed).
- **Security**: Server-side price/discount/stock calculation, atomic PostgreSQL stock updates, Razorpay HMAC-SHA256 verification, CSRF protection, rate limiting, and strict CSP/XSS escaping.

## Setup (Local or Vercel + Supabase)

1. Copy `.env.example` to `.env` and fill in your Supabase **Transaction Pooler** URI:
   ```env
   DATABASE_URL=postgresql://postgres.YOUR_PROJECT_REF:YOUR_DB_PASSWORD@aws-0-REGION.pooler.supabase.com:6543/postgres
   SHOP_SECRET_KEY=your_long_random_secret
   ```
2. Install dependencies & run locally:
   ```bash
   pip install -r requirements.txt
   python app.py
   ```
   Tables and starter grocery products are created automatically on first request (or run `supabase_schema.sql` in the Supabase SQL Editor).

## Deploy to Vercel
1. Push this repository to GitHub:
   ```bash
   git add -A
   git commit -m "FreshMart Supabase & Vercel ready"
   git push -u origin main
   ```
2. Import the GitHub repository in [vercel.com/new](https://vercel.com/new).
3. Add `DATABASE_URL` and `SHOP_SECRET_KEY` (and optional `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET`) in **Vercel → Project → Settings → Environment Variables**, then deploy.
