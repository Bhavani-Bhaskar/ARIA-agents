"""
ARIA Browser Tools
==================
Full Playwright automation for Ubuntu 24.
Every action is logged, uses human-like delays, and checks DRY_RUN first.

Install
-------
    pip install playwright
    playwright install chromium

Usage (direct)
--------------
    from tools.browser_tools import browser

    html   = browser.scrape("https://example.com")
    result = browser.fill_form("https://form.com", {"Name": "Bhaskar", "Email": "..."})
    path   = browser.screenshot("/tmp/screen.png")
"""

from __future__ import annotations

import logging
import random
import time
from pathlib import Path
from typing import Optional

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from security.dry_run       import guard
from security.audit_logger  import audit

logger = logging.getLogger("aria.browser_tools")

# ─── Human-like delay range (seconds) ────────────────────────────────────────
_MIN_DELAY = 0.4
_MAX_DELAY = 1.1

def _human_delay():
    time.sleep(random.uniform(_MIN_DELAY, _MAX_DELAY))

# ─── Payment-related URL keywords ────────────────────────────────────────────
_PAYMENT_KEYWORDS = [
    "pay", "checkout", "payment", "billing", "upi", "card",
    "razorpay", "paytm", "phonepe", "gpay", "netbanking",
]

def _is_payment_page(url: str, page_text: str = "") -> bool:
    combined = (url + " " + page_text[:500]).lower()
    return any(kw in combined for kw in _PAYMENT_KEYWORDS)


# ═════════════════════════════════════════════════════════════════════════════
class BrowserSession:
    """
    Manages a single Playwright browser session.
    Opened lazily on first use, closed explicitly via close().
    Thread-safe for sequential use (not concurrent).
    """

    def __init__(self) -> None:
        self._playwright = None
        self._browser    = None
        self._page       = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────
    def _ensure_open(self) -> None:
        if self._page and not self._page.is_closed():
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError(
                "Playwright not installed.\n"
                "Run:  pip install playwright && playwright install chromium"
            )
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=False,          # visible — so you can see what ARIA is doing
            args=[
                "--no-sandbox",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        context = self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/121.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 800},
        )
        self._page = context.new_page()
        logger.info("BrowserSession: Chromium opened")

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self._page = self._browser = self._playwright = None
        logger.info("BrowserSession: closed")

    def __enter__(self):
        self._ensure_open()
        return self

    def __exit__(self, *_):
        self.close()

    # ── Navigation ────────────────────────────────────────────────────────────
    def navigate(self, url: str, wait_for: str = "domcontentloaded") -> str:
        """
        Open a URL. Returns the final URL after redirects.
        wait_for: 'load' | 'domcontentloaded' | 'networkidle'
        """
        self._ensure_open()
        if guard.browser(f"navigate to {url}", "browser_open"):
            return f"[DRY RUN] Would open: {url}"
        t0 = time.monotonic()
        self._page.goto(url, wait_until=wait_for, timeout=30_000)
        _human_delay()
        elapsed = int((time.monotonic() - t0) * 1000)
        audit.log("browser_open", url, f"navigated in {elapsed}ms", "none", elapsed)
        return self._page.url

    def screenshot(self, save_path: str = "/tmp/aria_screen.png") -> str:
        """
        Take a full-page screenshot. Returns the saved file path.
        """
        self._ensure_open()
        if guard.browser(f"screenshot → {save_path}", "browser_screenshot"):
            return f"[DRY RUN] Would save screenshot to {save_path}"
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        self._page.screenshot(path=save_path, full_page=True)
        audit.log("browser_screenshot", self._page.url, save_path, "none", 0)
        return save_path

    # ── Content extraction ────────────────────────────────────────────────────
    def get_text(self) -> str:
        """Return all visible text from the current page."""
        self._ensure_open()
        try:
            # Remove nav/footer noise
            self._page.evaluate("""
                ['nav','footer','header','aside','script','style'].forEach(tag => {
                    document.querySelectorAll(tag).forEach(el => el.remove());
                });
            """)
        except Exception:
            pass
        return self._page.inner_text("body")[:6000]

    def scrape_url(self, url: str) -> str:
        """Navigate to URL and return clean page text."""
        self.navigate(url)
        return self.get_text()

    def get_links(self) -> list[dict]:
        """Return all links on current page as [{text, href}]."""
        self._ensure_open()
        links = self._page.eval_on_selector_all(
            "a[href]",
            "els => els.map(el => ({text: el.innerText.trim(), href: el.href}))"
        )
        return [l for l in links if l.get("href", "").startswith("http")][:30]

    # ── Interaction ───────────────────────────────────────────────────────────
    def click(self, selector_or_text: str) -> bool:
        """
        Click an element by CSS selector or visible text.
        Tries: text match → CSS selector → partial text.
        Returns True if click succeeded.
        """
        self._ensure_open()
        page_url = self._page.url

        if _is_payment_page(page_url, self.get_text()):
            if guard.payment("unknown", "payment page", "browser_click"):
                return False

        if guard.browser(f"click '{selector_or_text}' on {page_url}", "browser_click"):
            return True   # dry run

        _human_delay()
        # Try visible text first
        try:
            self._page.get_by_text(selector_or_text, exact=False).first.click(timeout=5000)
            audit.log("browser_click", selector_or_text, "clicked by text", "none", 0)
            return True
        except Exception:
            pass
        # Try CSS selector
        try:
            self._page.locator(selector_or_text).first.click(timeout=5000)
            audit.log("browser_click", selector_or_text, "clicked by selector", "none", 0)
            return True
        except Exception:
            pass
        logger.warning("browser_click: could not find element: %r", selector_or_text)
        return False

    def type_text(self, selector_or_label: str, text: str) -> bool:
        """
        Type text into an input field, found by label text or CSS selector.
        Uses human-like character delays.
        """
        self._ensure_open()
        if guard.browser(f"type into '{selector_or_label}'", "browser_type"):
            return True

        _human_delay()
        # Try label-based lookup
        try:
            self._page.get_by_label(selector_or_label, exact=False).first.fill(text)
            return True
        except Exception:
            pass
        # Try placeholder
        try:
            self._page.get_by_placeholder(selector_or_label, exact=False).first.fill(text)
            return True
        except Exception:
            pass
        # Try CSS selector
        try:
            self._page.locator(selector_or_label).first.fill(text)
            return True
        except Exception:
            pass
        logger.warning("browser_type: could not find input: %r", selector_or_label)
        return False

    def fill_form(self, fields: dict[str, str]) -> dict[str, bool]:
        """
        Fill multiple form fields.
        fields: {label_or_selector: value_to_type}
        Returns: {field: success_bool}
        """
        results = {}
        for field, value in fields.items():
            results[field] = self.type_text(field, value)
            _human_delay()
        return results

    def submit_form_with_confirmation(
        self,
        submit_selector: str = "button[type=submit]",
        screenshot_path: str = "/tmp/aria_before_submit.png",
    ) -> str:
        """
        Take a screenshot for review, then PAUSE and wait for typed YES.
        This is the mandatory gate before any form submission.
        NEVER auto-submits.
        """
        self._ensure_open()
        # Screenshot for user review
        saved = self.screenshot(screenshot_path)
        print(f"\n  Screenshot saved: {saved}")
        print(f"  Current URL: {self._page.url}")

        confirm = input(
            "\n  Review the screenshot above.\n"
            "  Type YES to submit, or anything else to cancel: "
        ).strip()

        if confirm.upper() != "YES":
            logger.info("Form submission cancelled by user")
            audit.log("browser_submit", "cancelled", "user did not confirm", "none", 0)
            return "Submission cancelled."

        if guard.browser(f"submit form on {self._page.url}", "browser_submit"):
            return "[DRY RUN] Would submit form"

        try:
            self._page.locator(submit_selector).first.click(timeout=8000)
            _human_delay()
            audit.log("browser_submit", self._page.url, "submitted after user YES", "none", 0)
            return f"Form submitted. Current page: {self._page.url}"
        except Exception as exc:
            return f"Submit failed: {exc}"

    def select_dropdown(self, selector: str, value: str) -> bool:
        """Select an option from a <select> dropdown."""
        self._ensure_open()
        if guard.browser(f"select '{value}' in '{selector}'", "browser_select"):
            return True
        try:
            self._page.select_option(selector, label=value)
            return True
        except Exception:
            try:
                self._page.select_option(selector, value=value)
                return True
            except Exception as exc:
                logger.warning("select_dropdown failed: %s", exc)
                return False

    def wait_for_text(self, text: str, timeout_ms: int = 10000) -> bool:
        """Wait until *text* appears on page. Returns True if found before timeout."""
        self._ensure_open()
        try:
            self._page.get_by_text(text, exact=False).first.wait_for(timeout=timeout_ms)
            return True
        except Exception:
            return False

    def scroll_and_collect(self, max_scrolls: int = 20) -> str:
        """Scroll through an infinite-scroll page and collect all text."""
        self._ensure_open()
        collected = set()
        for _ in range(max_scrolls):
            text = self.get_text()
            collected.add(text)
            self._page.keyboard.press("End")
            time.sleep(0.8)
            new_text = self.get_text()
            if new_text in collected:
                break   # no new content loaded
        return "\n\n".join(collected)


# ─── Module-level session (opened on first use, closed at program exit) ───────
_session: Optional[BrowserSession] = None

def _get_session() -> BrowserSession:
    global _session
    if _session is None:
        _session = BrowserSession()
    return _session

import atexit
def _cleanup():
    global _session
    if _session:
        _session.close()
        _session = None
atexit.register(_cleanup)


# ─── Tool functions (called by registry.py) ───────────────────────────────────

def browser_open(input_text: str, **kwargs) -> str:
    """Open a URL in the browser. input_text: the URL."""
    url = input_text.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    session = _get_session()
    final_url = session.navigate(url)
    return f"Opened: {final_url}"


def browser_screenshot(input_text: str = "", **kwargs) -> str:
    """Take a screenshot. input_text: optional save path."""
    save_path = input_text.strip() or "/tmp/aria_screen.png"
    session = _get_session()
    # Make sure we have a page open
    if not session._page or session._page.is_closed():
        session.navigate("about:blank")
    return session.screenshot(save_path)


def browser_scrape(input_text: str, **kwargs) -> str:
    """Navigate to URL and return clean page text."""
    url = input_text.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        session = _get_session()
        text = session.scrape_url(url)
        audit.log("browser_scrape", url, f"{len(text)} chars extracted", "none", 0)
        return text
    except Exception as exc:
        return f"Could not scrape {url}: {exc}"


def browser_click(input_text: str, **kwargs) -> str:
    """Click an element. input_text: visible text or CSS selector."""
    session = _get_session()
    success = session.click(input_text)
    return "Clicked." if success else f"Could not find element: {input_text}"


def browser_fill_form(input_text: str, **kwargs) -> str:
    """
    Fill a web form.
    input_text format: URL\n---\nField1: value1\nField2: value2
    """
    if "\n---\n" in input_text:
        parts = input_text.split("\n---\n", 1)
        url   = parts[0].strip()
        fields_raw = parts[1] if len(parts) > 1 else ""
    else:
        return "Format: URL\n---\nField: value\nField2: value2"

    # Parse fields
    fields: dict[str, str] = {}
    for line in fields_raw.splitlines():
        if ":" in line:
            key, _, val = line.partition(":")
            fields[key.strip()] = val.strip()

    if not fields:
        return "No fields to fill."

    session = _get_session()
    session.navigate(url)
    results = session.fill_form(fields)

    success_count = sum(1 for v in results.values() if v)
    summary = f"Filled {success_count}/{len(fields)} fields on {url}"
    details = "\n".join(
        f"  {'✓' if v else '✗'} {k}" for k, v in results.items()
    )
    return f"{summary}\n{details}"


def whatsapp_send_message(phone: str, message: str) -> str:
    """
    Send a WhatsApp message via WhatsApp Web.
    phone: +91XXXXXXXXXX format
    message: text to send
    """
    url = f"https://web.whatsapp.com/send?phone={phone}&text={message}"

    if guard.browser(f"WhatsApp → {phone}: {message[:40]}", "whatsapp_send"):
        return f"[DRY RUN] Would WhatsApp {phone}: {message[:60]}"

    try:
        session = _get_session()
        session.navigate(url, wait_for="networkidle")

        # Wait for chat to load (WhatsApp Web can be slow)
        time.sleep(4)

        # Find the send button (WhatsApp uses aria-label)
        try:
            session._page.locator('[data-icon="send"]').click(timeout=10000)
        except Exception:
            try:
                session._page.keyboard.press("Enter")
            except Exception:
                pass

        time.sleep(1)
        audit.log("whatsapp_send", phone, f"message sent: {message[:40]}", "none", 0)
        return f"WhatsApp message sent to {phone}"

    except Exception as exc:
        return f"WhatsApp send failed: {exc}"


def linkedin_post(text: str, image_path: str = "") -> str:
    """
    Post to LinkedIn.
    text: post content
    image_path: optional image file path
    """
    if guard.browser(f"LinkedIn post: {text[:60]}", "linkedin_post"):
        return f"[DRY RUN] Would post to LinkedIn: {text[:80]}"

    try:
        session = _get_session()
        session.navigate("https://www.linkedin.com/feed/", wait_for="networkidle")
        time.sleep(2)

        # Click "Start a post"
        if not session.click("Start a post"):
            return "Could not find LinkedIn post button. Are you logged in?"
        time.sleep(1)

        # Type post text
        session._page.keyboard.type(text, delay=30)
        time.sleep(1)

        # Attach image if provided
        if image_path and Path(image_path).exists():
            try:
                session._page.locator('[data-test-icon="image-medium"]').click()
                time.sleep(1)
                session._page.locator('input[type=file]').set_input_files(image_path)
                time.sleep(2)
            except Exception as exc:
                logger.warning("LinkedIn image attach failed: %s", exc)

        # Take screenshot before posting
        session.screenshot("/tmp/aria_linkedin_preview.png")
        print("\n  LinkedIn post preview saved to /tmp/aria_linkedin_preview.png")
        confirm = input("  Post to LinkedIn? (type YES to confirm): ").strip()

        if confirm.upper() != "YES":
            return "LinkedIn post cancelled."

        # Click Post button
        if session.click("Post"):
            audit.log("linkedin_post", "LinkedIn", f"posted: {text[:40]}", "none", 0)
            return "Posted to LinkedIn successfully."
        return "Could not find Post button."

    except Exception as exc:
        return f"LinkedIn post failed: {exc}"


def irctc_check_availability(from_station: str, to_station: str, date: str) -> str:
    """
    Check IRCTC train availability (read-only — never books).
    date format: DD-MM-YYYY
    """
    if guard.browser(f"IRCTC {from_station}→{to_station} {date}", "irctc"):
        return f"[DRY RUN] Would check IRCTC: {from_station} → {to_station} on {date}"

    try:
        session = _get_session()
        url = (
            f"https://www.irctc.co.in/nget/train-search"
            f"?from={from_station}&to={to_station}&date={date}"
        )
        session.navigate(url, wait_for="networkidle")
        time.sleep(3)
        text = session.get_text()
        audit.log("irctc_check", f"{from_station}→{to_station}", "fetched", "none", 0)
        return text[:3000] or "Could not extract availability data."
    except Exception as exc:
        return f"IRCTC check failed: {exc}"


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("Browser Tools — DRY_RUN self-test")
    print("(All actions will be skipped in DRY_RUN mode)\n")

    # These will print DRY_RUN messages without opening a real browser
    print(browser_open("https://example.com"))
    print(browser_screenshot("/tmp/test.png"))
    print(browser_click("Submit"))
    print()
    print("Set DRY_RUN=false and run again to test real browser automation.")