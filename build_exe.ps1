# Rebuild FreshMartAdmin.exe standalone shopkeeper POS desktop application
python -m PyInstaller --noconfirm --clean --onefile --windowed --name FreshMartAdmin `
  --add-data "templates;templates" `
  --add-data "static;static" `
  --hidden-import app `
  --hidden-import db `
  --hidden-import security `
  --hidden-import printer_service `
  --collect-all psycopg `
  --collect-all psycopg_binary `
  desktop_admin.py
