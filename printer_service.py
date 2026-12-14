"""Windows Print Spooler & local configuration service for the FreshMart Admin Desktop app."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
from typing import Any


def get_config_dir() -> str:
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(appdata, "FreshMartPOS")
    os.makedirs(path, exist_ok=True)
    return path


def get_config_path() -> str:
    return os.path.join(get_config_dir(), "config.json")


def load_desktop_config() -> dict[str, Any]:
    path = get_config_path()
    defaults: dict[str, Any] = {
        "database_url": "",
        "shop_secret_key": "",
        "printer_name": "",
        "print_mode": "native_silent",
    }
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except Exception:
            pass
    if not defaults.get("shop_secret_key"):
        defaults["shop_secret_key"] = secrets.token_hex(32)
        save_desktop_config(defaults)
    return defaults


def save_desktop_config(updates: dict[str, Any]) -> dict[str, Any]:
    path = get_config_path()
    current = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                current = loaded
        except Exception:
            pass
    current.update(updates)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(current, fh, indent=2)
    return current


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def list_windows_printers() -> dict[str, Any]:
    """Return installed Windows printers and the system default printer."""
    if os.name != "nt":
        return {"default": "", "printers": []}

    ps_script = (
        "Add-Type -AssemblyName System.Drawing; "
        "$p = @([System.Drawing.Printing.PrinterSettings]::InstalledPrinters); "
        "$d = (New-Object System.Drawing.Printing.PrinterSettings).PrinterName; "
        "[pscustomobject]@{ default = $d; printers = $p } | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=_creation_flags(),
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"default": "", "printers": [], "error": proc.stderr.strip()}

    data = json.loads(proc.stdout.strip())
    printers = data.get("printers") or []
    if isinstance(printers, str):
        printers = [printers]
    return {"default": data.get("default") or "", "printers": printers}


def format_receipt_text(order: dict[str, Any], shop_settings: dict[str, Any]) -> str:
    """Format an 80mm / 38-column plain-text thermal receipt."""
    sym = shop_settings.get("currency_symbol", "₹")
    # Use ASCII Rs. fallback on thermal printers if currency symbol is ₹
    money = lambda paise: f"{sym}{(int(paise or 0) / 100):.2f}"  # noqa: E731
    w = 38
    line = "-" * w

    def row(left: str, right: str) -> str:
        l_txt = left[: max(1, w - len(right) - 1)]
        spaces = max(1, w - len(l_txt) - len(right))
        return f"{l_txt}{' ' * spaces}{right}"

    lines = [
        (shop_settings.get("shop_name") or "FreshMart.").center(w),
    ]
    if shop_settings.get("shop_address"):
        lines.append(str(shop_settings["shop_address"])[:w].center(w))
    if shop_settings.get("shop_phone"):
        lines.append(f"Tel: {shop_settings['shop_phone']}"[:w].center(w))
    if shop_settings.get("gst_number"):
        lines.append(f"GSTIN: {shop_settings['gst_number']}"[:w].center(w))

    lines.extend(
        [
            line,
            row(f"BILL: {order.get('order_code', '')}", "PAID (RZP)" if order.get("payment_method") == "razorpay" else "COD"),
            f"Customer: {order.get('customer_name', '')}"[:w],
            f"Phone:    {order.get('customer_phone', '')}"[:w],
            f"Addr:     {order.get('customer_address', '')}"[:w],
        ]
    )
    if order.get("special_note"):
        lines.append(f"NOTE: {order['special_note']}"[:w])

    lines.append(line)
    lines.append(row("ITEM", "AMT"))
    for it in order.get("items", []):
        label = f"{it.get('quantity', 1)}x {it.get('product_name', '')}"
        amt = money(it.get("line_total_paise", 0))
        lines.append(row(label, amt))

    lines.append(line)
    lines.append(row("Subtotal", money(order.get("subtotal_paise", 0))))
    if int(order.get("discount_paise", 0) or 0) > 0:
        lines.append(row("Stamp Reward (10%)", f"-{money(order['discount_paise'])}"))
    fee = int(order.get("delivery_fee_paise", 0) or 0)
    lines.append(row("Delivery", "FREE" if fee == 0 else money(fee)))
    lines.append(line)
    lines.append(row("TOTAL", money(order.get("total_paise", 0))))
    lines.append(line)
    lines.append("Thank you for shopping fresh!".center(w))
    lines.append("5 Orders = 10% OFF Stamp Card".center(w))
    return "\n".join(lines) + "\n"


def print_receipt_native(order: dict[str, Any], shop_settings: dict[str, Any], printer_name: str = "") -> dict[str, Any]:
    """Print receipt silently to a Windows printer via System.Drawing.Printing."""
    if os.name != "nt":
        raise RuntimeError("Direct Windows printing is only supported on Windows.")

    receipt_text = format_receipt_text(order, shop_settings)
    tmp_fd, tmp_path = tempfile.mkstemp(prefix="freshmart_bill_", suffix=".txt")
    os.close(tmp_fd)

    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(receipt_text)

        # Pass file path & printer name via environment variables to avoid shell injection
        env = os.environ.copy()
        env["FM_RECEIPT_FILE"] = tmp_path
        env["FM_PRINTER_NAME"] = printer_name.strip()

        ps_script = """
Add-Type -AssemblyName System.Drawing
$lines = Get-Content -LiteralPath $env:FM_RECEIPT_FILE -Encoding UTF8
$doc = New-Object System.Drawing.Printing.PrintDocument
$doc.PrintController = New-Object System.Drawing.Printing.StandardPrintController
if ($env:FM_PRINTER_NAME) {
    $doc.PrinterSettings.PrinterName = $env:FM_PRINTER_NAME
}
if (-not $doc.PrinterSettings.IsValid) {
    throw ("Selected printer is not valid or unavailable: " + $doc.PrinterSettings.PrinterName)
}
$doc.DocumentName = "FreshMart Receipt"
$font = New-Object System.Drawing.Font("Courier New", 9)
$script:lineIndex = 0
$doc.add_PrintPage({
    param($sender, $e)
    $y = 12
    $lh = $font.GetHeight($e.Graphics) + 2
    $brush = [System.Drawing.Brushes]::Black
    while ($script:lineIndex -lt $lines.Count) {
        if (($y + $lh) -gt $e.MarginBounds.Bottom -and $e.MarginBounds.Bottom -gt 0) {
            $e.HasMorePages = $true
            return
        }
        $e.Graphics.DrawString($lines[$script:lineIndex], $font, $brush, 12, $y)
        $y += $lh
        $script:lineIndex++
    }
    $e.HasMorePages = $false
})
$usedPrinter = $doc.PrinterSettings.PrinterName
$doc.Print()
$font.Dispose()
Write-Output $usedPrinter
"""
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=_creation_flags(),
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "Unknown printer error").strip()
            raise RuntimeError(err)

        return {"ok": True, "printer": proc.stdout.strip() or printer_name}
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
