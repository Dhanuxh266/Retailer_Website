"""Vercel Serverless Function entrypoint for the FreshMart Flask app."""

import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app import app  # noqa: E402


class _VercelPathMiddleware:
    """Restore original request path if Vercel rewrite maps a route to /api/index."""

    def __init__(self, wsgi_app) -> None:
        self._wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path in ("/api/index", "/api/index.py"):
            orig = (
                environ.get("HTTP_X_VERCEL_ORIGINAL_PATH")
                or environ.get("HTTP_X_FORWARDED_URI")
                or environ.get("HTTP_X_NOW_ROUTE_MATCHES")
                or "/"
            )
            if "?" in orig:
                orig_path, orig_qs = orig.split("?", 1)
                if not environ.get("QUERY_STRING"):
                    environ["QUERY_STRING"] = orig_qs
                orig = orig_path
            if orig.startswith("/") and not orig.startswith("/api/index"):
                environ["PATH_INFO"] = orig
            else:
                environ["PATH_INFO"] = "/"
        return self._wsgi_app(environ, start_response)


if not getattr(app, "_vercel_path_wrapped", False):
    app.wsgi_app = _VercelPathMiddleware(app.wsgi_app)
    app._vercel_path_wrapped = True
