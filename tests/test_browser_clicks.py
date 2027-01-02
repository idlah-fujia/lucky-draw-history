"""Browser checks that designer and claim buttons can actually be pressed."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.test_spin import ID_A

ROOT = Path(__file__).resolve().parents[1]
playwright = pytest.importorskip("playwright.sync_api")


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(scope="module")
def demo_base():
    port = _free_port()
    env = os.environ.copy()
    env.update(
        {
            "ADMIN_OWNER_EMAILS": "owner@example.test",
            "SESSION_SECRET": "demo-session-secret-value",
            "SKIP_STARTUP_REFRESH": "1",
            "CLAIM_LINK_SECRET": "claim-link-secret-for-demo",
            "PORT": str(port),
            "PYTHONPATH": str(ROOT),
            "OTP_DEV_FILE": str(ROOT / ".otp-dev-code"),
        }
    )
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "demo_server.py")],
        cwd=str(ROOT),
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(base + "/healthz", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError("demo server did not start")
    yield base
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    otp_file = ROOT / ".otp-dev-code"
    if otp_file.exists():
        otp_file.unlink()


def _hits_control(page, selector: str) -> bool:
    return page.evaluate(
        """(selector) => {
          const el = document.querySelector(selector);
          if (!el) return false;
          const rect = el.getBoundingClientRect();
          const x = rect.left + rect.width / 2;
          const y = rect.top + Math.min(rect.height / 2, Math.max(8, rect.height / 2));
          const top = document.elementFromPoint(x, y);
          return !!(top && (top === el || el.contains(top)));
        }""",
        selector,
    )


@pytest.mark.parametrize("width,height", [(390, 664), (390, 844), (768, 900), (1024, 900), (1440, 900)])
def test_designer_login_button_is_visible_and_submits(demo_base, width, height):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=width <= 768,
            is_mobile=width <= 430,
        )
        page = context.new_page()
        posts = []
        page.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
        page.goto(demo_base + "/id/login", wait_until="networkidle")
        button = page.locator("button[type=submit]")
        button.scroll_into_view_if_needed()
        box = button.bounding_box()
        assert box is not None
        assert box["height"] >= 44
        assert _hits_control(page, "button[type=submit]")
        page.fill("#email", "nobody@example.test")
        page.fill("#phone", "31230001")
        button.click()
        page.wait_for_url("**/id/login", timeout=8000)
        assert any(url.endswith("/id/login") for url in posts)
        assert "Enter the code" in page.locator("h1").inner_text()
        context.close()
        browser.close()


def test_claim_buttons_work_on_mobile_and_desktop(demo_base):
    from playwright.sync_api import sync_playwright

    otp_file = ROOT / ".otp-dev-code"
    if otp_file.exists():
        otp_file.unlink()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for width, height in ((390, 844), (1440, 900)):
            context = browser.new_context(viewport={"width": width, "height": height}, has_touch=width < 768, is_mobile=width < 768)
            page = context.new_page()
            page.goto(demo_base + "/id/login", wait_until="networkidle")
            page.fill("#email", "robin@example.test")
            page.fill("#phone", ID_A)
            page.locator("button[type=submit]").click()
            page.wait_for_selector("#code")
            deadline = time.time() + 5
            code = ""
            while time.time() < deadline:
                if otp_file.exists():
                    code = otp_file.read_text(encoding="utf-8").strip()
                    if code:
                        break
                time.sleep(0.1)
            assert code, "dev OTP was not written"
            page.fill("#code", code)
            page.locator("button[type=submit]").click()
            page.wait_for_url("**/id", timeout=8000)
            claim = page.locator("a.claim-status-link").first
            assert claim.count() >= 1
            claim.scroll_into_view_if_needed()
            assert _hits_control(page, "a.claim-status-link")
            claim.click()
            page.wait_for_selector("button[type=submit]")
            start = page.locator("button[type=submit]")
            start.scroll_into_view_if_needed()
            page.evaluate("() => window.scrollBy(0, 24)")
            assert _hits_control(page, "button[type=submit]")
            start.click()
            page.wait_for_selector("#delivery_address")
            if width < 768:
                page.goto(demo_base + "/id", wait_until="networkidle")
                page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
                overlap = page.evaluate(
                    """() => {
                      const nav = document.querySelector('.nav-bottom');
                      if (!nav) return false;
                      const navTop = nav.getBoundingClientRect().top;
                      const nodes = [...document.querySelectorAll('main a, main button, main td, footer')];
                      return nodes.some((node) => {
                        const rect = node.getBoundingClientRect();
                        return rect.height > 0 && rect.bottom > navTop + 1 && rect.top < navTop;
                      });
                    }"""
                )
                assert overlap is False
            context.close()
        browser.close()
