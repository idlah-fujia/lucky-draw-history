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
    ("GET", "/login/admin"): "login_form",
    ("GET", "/admin/login"): "login_form",
    ("POST", "/login"): "login",
    ("POST", "/login/admin"): "login",
    ("POST", "/admin/login"): "login",
    ("POST", "/logout"): "logout",
    ("POST", "/admin/logout"): "logout",
    ("POST", "/lookup"): "lookup",
    ("POST", "/lookup/clear"): "lookup_clear",
    ("GET", "/results"): "results",
    ("GET", "/admin"): "admin_view",
    ("POST", "/admin/refresh"): "admin_refresh",
    ("GET", "/healthz"): "healthz",
    ("GET", "/admin/claims"): "admin_claims",
}


def public_path(path: str) -> str:
    if path.startswith("/claim/"):
        rest = path.split("/", 3)
        suffix = "/" + rest[3] if len(rest) > 3 else ""
        return "/claim/[redacted]" + suffix
    if path.startswith("/admin/claims/") and "/proof/" in path:
        return "/admin/claims/[id]/proof"
    if path.startswith("/admin/claims/"):
        return "/admin/claims/[id]"
    return path


def event_name(method: str, path: str, status: int) -> str:
    if status == 403 and path.startswith("/admin"):
        return "admin_forbidden"
    if status in (401, 303) and path not in ("/login", "/login/code", "/login/admin", "/admin/login") and method in ("GET", "HEAD", "POST"):
        if status == 401:
            return "unauthorized"
    if status == 403 and method == "POST":
        return "csrf_or_forbidden"
    return _EVENT_BY_ROUTE.get((method, path), "request")


def log_admin_action(action: str, role: str) -> None:
    logger.info(
        "ts=%s event=admin_action action=%s role=%s",
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        action,
        role or "admin",
    )


def log_access(request: Request, status: int, role: str, duration_ms: int = 0) -> None:
    path = request.scope.get("path", request.url.path)
    method = request.method
    logged_path = public_path(path)
    logger.info(
        "ts=%s event=%s role=%s method=%s path=%s status=%s duration_ms=%s ip=%s",
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        event_name(method, logged_path, status),
        role or "anonymous",
        method,
        logged_path,
        status,
        duration_ms,
        client_ip(request),
    )
