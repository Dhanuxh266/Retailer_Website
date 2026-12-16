"""Standalone Windows Desktop Launcher for FreshMart Shopkeeper Admin POS."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from dotenv import load_dotenv
from werkzeug.serving import make_server

import printer_service


def _exe_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _bootstrap_env() -> None:
    exe_env = os.path.join(_exe_dir(), ".env")
    if os.path.exists(exe_env):
        load_dotenv(exe_env, override=False)
    else:
        load_dotenv(override=False)

    cfg = printer_service.load_desktop_config()
    if not os.environ.get("DATABASE_URL") and cfg.get("database_url"):
        os.environ["DATABASE_URL"] = cfg["database_url"]
    if not os.environ.get("SHOP_SECRET_KEY") and cfg.get("shop_secret_key"):
        os.environ["SHOP_SECRET_KEY"] = cfg["shop_secret_key"]

    # Enable Admin routes strictly inside this local 127.0.0.1 desktop process
    os.environ["FRESHMART_LOCAL_ADMIN"] = "1"


def _find_free_port(preferred: int = 5055) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return 5055


def _find_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def _open_app_window(url: str) -> None:
    browser = _find_app_browser()
    if browser:
        try:
            subprocess.Popen([browser, f"--app={url}", "--new-window"])
            return
        except OSError:
            pass
    webbrowser.open(url)


def main() -> None:
    _bootstrap_env()
    from app import app  # noqa: E402
    from db import close_pool, db_transaction, get_connection, init_db  # noqa: E402

    port = _find_free_port(5055)
    server = make_server("127.0.0.1", port, app, threaded=True)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    admin_url = f"http://127.0.0.1:{port}/admin"
    display_url = f"http://127.0.0.1:{port}/display"

    root = tk.Tk()
    root.title("FreshMart. Counter POS")
    root.geometry("420x305")
    root.resizable(False, False)
    root.configure(bg="#111214")

    tk.Label(
        root,
        text="FreshMart. Counter POS",
        font=("Segoe UI", 15, "bold"),
        fg="#FFFFFF",
        bg="#111214",
    ).pack(pady=(16, 4))

    status_var = tk.StringVar(value="Checking Supabase connection...")
    tk.Label(
        root,
        textvariable=status_var,
        font=("Segoe UI", 10),
        fg="#C4E16B",
        bg="#111214",
        wraplength=370,
    ).pack(pady=(2, 12))

    btn_style = {
        "font": ("Segoe UI", 10, "bold"),
        "bd": 0,
        "padx": 14,
        "pady": 8,
        "cursor": "hand2",
        "width": 30,
    }

    store_open_state = {"open": True}
    store_btn_var = tk.StringVar(value="Shop Status: Checking...")
    store_toggle_btn = tk.Button(
        root,
        textvariable=store_btn_var,
        bg="#26282C",
        fg="#FFFFFF",
        **btn_style,
    )
    store_toggle_btn.pack(pady=4)

    def refresh_store_btn_ui(is_open: bool) -> None:
        store_open_state["open"] = is_open
        if is_open:
            store_btn_var.set("Shop OPEN (Click to Turn Off Orders)")
            store_toggle_btn.configure(bg="#23472B", fg="#C4E16B")
        else:
            store_btn_var.set("Shop CLOSED (Click to Resume Orders)")
            store_toggle_btn.configure(bg="#6B241E", fg="#FFD4CE")

    def toggle_store_open() -> None:
        next_open = not store_open_state["open"]
        store_btn_var.set("Updating shop status...")

        def worker() -> None:
            try:
                with db_transaction() as conn:
                    conn.execute(
                        "INSERT INTO settings (key, value) VALUES ('store_is_open', %s) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        ("1" if next_open else "0",),
                    )
                root.after(0, lambda: refresh_store_btn_ui(next_open))
            except Exception:
                root.after(0, lambda: status_var.set("Failed to update shop status (check internet)"))

        threading.Thread(target=worker, daemon=True).start()

    store_toggle_btn.configure(command=toggle_store_open)

    tk.Button(
        root,
        text="Open Admin Counter Window",
        bg="#C4E16B",
        fg="#141414",
        command=lambda: _open_app_window(admin_url),
        **btn_style,
    ).pack(pady=4)

    tk.Button(
        root,
        text="Open Live Product Display",
        bg="#26282C",
        fg="#FFFFFF",
        command=lambda: _open_app_window(display_url),
        **btn_style,
    ).pack(pady=4)

    def shutdown() -> None:
        try:
            server.shutdown()
            close_pool()
        finally:
            root.destroy()

    tk.Button(
        root,
        text="Quit POS Server",
        bg="#3A1F1D",
        fg="#FFD4CE",
        command=shutdown,
        **btn_style,
    ).pack(pady=(8, 12))

    def check_db_bg() -> None:
        try:
            init_db()
            conn = get_connection()
            try:
                row = conn.execute("SELECT value FROM settings WHERE key = 'store_is_open'").fetchone()
                is_open = (row["value"] == "1") if row else True
            finally:
                conn.close()
            root.after(0, lambda: (
                status_var.set(f"Online • Supabase Connected • Local port {port}"),
                refresh_store_btn_ui(is_open),
            ))
        except Exception:
            root.after(0, lambda: (
                status_var.set(f"Local port {port} • Enter Supabase URL in Admin window"),
                store_btn_var.set("Shop Status: Offline"),
            ))

    threading.Thread(target=check_db_bg, daemon=True).start()
    root.after(450, lambda: _open_app_window(admin_url))
    root.protocol("WM_DELETE_WINDOW", shutdown)
    root.mainloop()


if __name__ == "__main__":
    main()
