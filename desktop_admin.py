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
    from db import init_db  # noqa: E402

    port = _find_free_port(5055)
    server = make_server("127.0.0.1", port, app, threaded=True)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    admin_url = f"http://127.0.0.1:{port}/admin"
    display_url = f"http://127.0.0.1:{port}/display"

    root = tk.Tk()
    root.title("FreshMart. Counter POS")
    root.geometry("420x250")
    root.resizable(False, False)
    root.configure(bg="#111214")

    tk.Label(
        root,
        text="FreshMart. Counter POS",
        font=("Segoe UI", 15, "bold"),
        fg="#FFFFFF",
        bg="#111214",
    ).pack(pady=(18, 4))

    status_var = tk.StringVar(value="Checking Supabase connection...")
    status_lbl = tk.Label(
        root,
        textvariable=status_var,
        font=("Segoe UI", 10),
        fg="#C4E16B",
        bg="#111214",
        wraplength=370,
    )
    status_lbl.pack(pady=(2, 12))

    btn_style = {
        "font": ("Segoe UI", 10, "bold"),
        "bd": 0,
        "padx": 14,
        "pady": 8,
        "cursor": "hand2",
        "width": 28,
    }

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
            status_var.set(f"Online • Supabase Connected • Local port {port}")
        except Exception:
            status_var.set(f"Local port {port} • Enter Supabase URL in Admin window")

    threading.Thread(target=check_db_bg, daemon=True).start()
    root.after(450, lambda: _open_app_window(admin_url))
    root.protocol("WM_DELETE_WINDOW", shutdown)
    root.mainloop()


if __name__ == "__main__":
    main()
