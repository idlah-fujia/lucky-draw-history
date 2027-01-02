"""Responsive and accessibility checks for the history site redesign."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("ADMIN_OWNER_EMAILS", "owner@example.test")
os.environ.setdefault("DEMO_ADMIN_PASSWORD", "demo-admin-password")
os.environ.setdefault("SESSION_SECRET", "demo-session-secret-value")
os.environ.setdefault("CLAIM_LINK_SECRET", "claim-link-secret-for-demo")
os.environ.setdefault("SKIP_STARTUP_REFRESH", "1")

from app.claim_token import issue_claim_token
from app.id_session import ID_COOKIE, issue_id_session
from tests.test_spin import ID_A

BASE = os.environ.get("DEMO_BASE", "http://127.0.0.1:43123")
WIDTHS = (390, 768, 1024, 1440)
PAGES = (
    ("lookup", "/"),
    ("id_login", "/login"),
    ("admin_login", "/login/admin"),
    ("id_dashboard", "/id"),
    ("claim", None),
    ("admin_list", "/admin"),
    ("accounts", "/admin/accounts"),
    ("activity", "/admin/activity"),
)
ARTIFACTS = Path(os.environ.get("ARTIFACT_DIR", "/opt/cursor/artifacts/responsive"))
PASSWORD = os.environ.get("DEMO_ADMIN_PASSWORD", "demo-admin-password")


def wait_for_server(url: str, timeout: float = 20) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = httpx.get(url + "/healthz", timeout=1)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError("demo server did not start")


def csrf_and_login(client: httpx.Client) -> None:
    client.get("/login/admin")
    token = client.cookies.get("ldh_csrf") or ""
    response = client.post(
        "/login/admin",
        data={"email": "owner@example.test", "password": PASSWORD, "csrf_token": token},
        follow_redirects=False,
    )
    if response.status_code != 303:
        raise RuntimeError(f"admin login failed: {response.status_code} {response.text[:200]}")


def cookie_header(client: httpx.Client) -> list[dict[str, str]]:
    cookies = []
    for cookie in client.cookies.jar:
        cookies.append(
            {
                "name": cookie.name,
                "value": cookie.value,
                "domain": "127.0.0.1",
                "path": cookie.path or "/",
            }
        )
    return cookies


def overflow(page) -> bool:
    return page.evaluate(
        "() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
    )


def nav_state(page, width: int) -> dict[str, bool]:
    return page.evaluate(
        """(width) => {
          const desktop = document.querySelector('.nav-desktop');
          const bottom = document.querySelector('.nav-bottom');
          const desktopVisible = !!(desktop && getComputedStyle(desktop).display !== 'none');
          const bottomVisible = !!(bottom && getComputedStyle(bottom).display !== 'none');
          return { desktopVisible, bottomVisible, width };
        }""",
        width,
    )


def small_taps(page) -> list[str]:
    return page.evaluate(
        """() => {
          const nodes = [...document.querySelectorAll('a, button, input, select, textarea, summary')];
          const bad = [];
          for (const node of nodes) {
            const style = getComputedStyle(node);
            if (style.display === 'none' || style.visibility === 'hidden') continue;
            const rect = node.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0) continue;
            if (node.classList.contains('skip-link')) continue;
            if (node.closest('.status-legend')) continue;
            if (rect.height + 0.5 < 44 || rect.width + 0.5 < 44) {
              const label = (node.innerText || node.getAttribute('aria-label') || node.id || node.name || node.tagName).trim().slice(0, 40);
              bad.push(label + ' ' + Math.round(rect.width) + 'x' + Math.round(rect.height));
            }
          }
          return bad;
        }"""
    )


def focus_outline(page) -> bool:
    page.keyboard.press("Tab")
    return page.evaluate(
        """() => {
          const el = document.activeElement;
          if (!el) return false;
          const style = getComputedStyle(el);
          const width = parseFloat(style.outlineWidth || '0');
          return style.outlineStyle !== 'none' && width >= 2;
        }"""
    )


def main() -> int:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(
        {
            "DEMO_ADMIN_PASSWORD": PASSWORD,
            "ADMIN_OWNER_EMAILS": "owner@example.test",
            "SESSION_SECRET": "demo-session-secret-value",
            "SKIP_STARTUP_REFRESH": "1",
            "CLAIM_LINK_SECRET": "claim-link-secret-for-demo",
            "PORT": "43123",
            "PYTHONPATH": str(ROOT),
        }
    )
    server = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "demo_server.py")],
        cwd=str(ROOT),
        env=env,
    )
    results: dict[str, object] = {"pages": {}, "failures": []}
    try:
        wait_for_server(BASE)
        admin = httpx.Client(base_url=BASE, follow_redirects=True)
        csrf_and_login(admin)
        designer = httpx.Client(base_url=BASE, follow_redirects=True)
        designer.cookies.set(ID_COOKIE, issue_id_session("robin@example.test", ID_A))
        token = issue_claim_token("ABCD2345")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            for width in WIDTHS:
                for name, path in PAGES:
                    target = f"/claim/{token}" if name == "claim" else path
                    context = browser.new_context(viewport={"width": width, "height": 900})
                    if name in {"lookup", "admin_list", "accounts", "activity"}:
                        context.add_cookies(cookie_header(admin))
                    elif name in {"id_dashboard", "claim"}:
                        context.add_cookies(
                            [
                                {
                                    "name": ID_COOKIE,
                                    "value": issue_id_session("robin@example.test", ID_A),
                                    "domain": "127.0.0.1",
                                    "path": "/",
                                }
                            ]
                        )
                    page = context.new_page()
                    page.goto(BASE + target, wait_until="networkidle")
                    shot = ARTIFACTS / f"{name}_{width}.png"
                    page.screenshot(path=str(shot), full_page=True)
                    page_result = {
                        "url": target,
                        "overflow": overflow(page),
                        "nav": nav_state(page, width),
                        "focus": focus_outline(page),
                        "screenshot": str(shot),
                    }
                    if width < 768:
                        page_result["small_taps"] = small_taps(page)
                    results["pages"][f"{name}_{width}"] = page_result
                    signed_in = name in {"lookup", "id_dashboard", "claim", "admin_list", "accounts", "activity"}
                    if page_result["overflow"]:
                        results["failures"].append(f"{name}@{width}: horizontal overflow")
                    if signed_in:
                        nav = page_result["nav"]
                        if width < 768 and (nav["desktopVisible"] or not nav["bottomVisible"]):
                            results["failures"].append(f"{name}@{width}: expected bottom nav")
                        if width >= 768 and (nav["bottomVisible"] or not nav["desktopVisible"]):
                            results["failures"].append(f"{name}@{width}: expected top nav")
                    else:
                        nav = page_result["nav"]
                        if nav["desktopVisible"] or nav["bottomVisible"]:
                            results["failures"].append(f"{name}@{width}: login page should not show app nav")
                    if not page_result["focus"]:
                        results["failures"].append(f"{name}@{width}: focus outline missing")
                    if width < 768 and page_result.get("small_taps"):
                        results["failures"].append(
                            f"{name}@{width}: tap targets under 44px: {page_result['small_taps'][:8]}"
                        )
                    context.close()
            browser.close()
        admin.close()
        designer.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
    report = ARTIFACTS / "report.json"
    report.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps({"failures": results["failures"], "shots": str(ARTIFACTS)}, indent=2))
    return 1 if results["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
