"""Structured access logging that never records secrets or PII."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from starlette.requests import Request

from app.ratelimit import client_ip

logger = logging.getLogger("lucky_draw.audit")

# Query strings can hold designer numbers or names, so only the path is logged.
_EVENT_BY_ROUTE = {
    ("GET", "/"): "lookup_form",
    ("GET", "/login"): "login_form",
    ("GET", "/admin/login"): "login_form",
    ("POST", "/login"): "login",
    ("POST", "/admin/login"): "login",
    ("POST", "/logout"): "logout",
    ("POST", "/admin/logout"): "logout",
    ("POST", "/lookup"): "lookup",
    ("POST", "/lookup/clear"): "lookup_clear",
    ("GET", "/results"): "results",
    ("GET", "/admin"): "admin_view",
    ("POST", "/admin/refresh"): "admin_refresh",
    ("GET", "/healthz"): "healthz",
}


def event_name(method: str, path: str, status: int) -> str:
    if status == 403 and path.startswith("/admin"):
        return "admin_forbidden"
    if status in (401, 303) and path not in ("/login", "/admin/login") and method in ("GET", "HEAD", "POST"):
        if status == 401:
            return "unauthorized"
    if status == 403 and method == "POST":
        return "csrf_or_forbidden"
    return _EVENT_BY_ROUTE.get((method, path), "request")


def log_access(request: Request, status: int, role: str) -> None:
    path = request.scope.get("path", request.url.path)
    method = request.method
    logger.info(
        "ts=%s event=%s role=%s method=%s path=%s status=%s ip=%s",
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        event_name(method, path, status),
        role or "anonymous",
        method,
        path,
        status,
        client_ip(request),
    )
