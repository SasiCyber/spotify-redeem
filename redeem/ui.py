"""ui.py — resilient DOM helpers shared by recon.py and worker.py.

Everything here is text/attribute driven on purpose: Spotify reskins class
names weekly, but the visible labels and input types are stable.
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path

from config import SHOT_DIR

CHALLENGE_FRAME_HINTS = ("captcha", "arkose", "funcaptcha", "hcaptcha", "recaptcha")

# Footer text on every Spotify page says "protected by reCAPTCHA", so a plain
# substring hit is a false positive. Only real challenge surfaces count.
CHALLENGE_TEXT_HINTS = (
    "verify you are human", "i'm not a robot", "are you a robot",
    "press and hold", "confirm you're human", "complete the puzzle",
)


def shot(page, name: str, folder: Path = SHOT_DIR) -> str | None:
    path = folder / f"{name}_{datetime.now():%H%M%S}.png"
    try:
        page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception:
        return None


def dump(page, name: str, folder: Path) -> tuple[str | None, str | None]:
    folder.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%H%M%S")
    html_path = folder / f"{stamp}_{name}.html"
    png_path = folder / f"{stamp}_{name}.png"
    try:
        html_path.write_text(page.content(), encoding="utf-8", errors="replace")
    except Exception:
        html_path = None
    try:
        page.screenshot(path=str(png_path), full_page=True)
    except Exception:
        png_path = None
    return (str(html_path) if html_path else None,
            str(png_path) if png_path else None)


def body_text(page) -> str:
    try:
        return page.inner_text("body")
    except Exception:
        return ""


def has_text(page, *needles: str) -> bool:
    low = body_text(page).lower()
    return any(n.lower() in low for n in needles)


def wait_text(page, needles, timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if has_text(page, *needles):
            return True
        page.wait_for_timeout(600)
    return False


def first_visible(page, selectors):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def click_text(page, labels, tags=("button", "a", "div", "span"), timeout: int = 3000) -> str | None:
    """Exact text first (JS-click the nearest real control), then tag scan."""
    for label in labels:
        try:
            loc = page.get_by_text(label, exact=True)
            for i in range(min(loc.count(), 4)):
                el = loc.nth(i)
                if el.is_visible():
                    el.evaluate("""n => {
                        const c = n.closest('button,a,[role=button],input[type=submit]');
                        (c || n.closest('div') || n).click();
                    }""")
                    return label
        except Exception:
            pass
        for tag in tags:
            try:
                l2 = page.locator(f'{tag}:has-text("{label}")').first
                if l2.count() and l2.is_visible() and l2.is_enabled():
                    l2.click(timeout=timeout)
                    return label
            except Exception:
                continue
    return None


def dismiss_notice(page) -> bool:
    """Spotify throws a price-change / cookie notice over the CTA on first visit."""
    for sel in ("button:has-text('OK, Got it!')",
                "button:has-text('OK, Got it')",
                "button:has-text('Got it')"):
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=4000)
                page.wait_for_timeout(900)
                return True
        except Exception:
            continue

    try:
        loc = page.get_by_text(re.compile(r"^(ok,?\s*got\s*it!?)$", re.I))
        if loc.count():
            el = loc.first
            if el.is_visible():
                el.evaluate("""n => {
                    const c = n.closest('button,a,[role=button]');
                    (c || n).click();
                }""")
                page.wait_for_timeout(900)
                return True
    except Exception:
        pass

    for sel in ("button[data-testid=message-bar-close]",
                "button[aria-label*='lose' i]"):
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=2500)
                page.wait_for_timeout(700)
                return True
        except Exception:
            continue
    return False


def click_button_by_text(page, text: str) -> bool:
    """Prefer a real <button> whose label matches — Spotify's CTAs live there."""
    try:
        btn = page.locator(f"button:has-text('{text}')").first
        if btn.count() and btn.is_visible():
            btn.click(timeout=6000)
            return True
    except Exception:
        pass
    try:
        loc = page.get_by_text(text, exact=False)
        for i in range(min(loc.count(), 5)):
            el = loc.nth(i)
            if not el.is_visible():
                continue
            owner = el.locator("xpath=ancestor::button[1]")
            if owner.count():
                owner.first.click(timeout=6000)
                return True
    except Exception:
        pass
    return click_text(page, [text.lower()]) is not None


def fill_first(page, selectors, value: str) -> bool:
    el = first_visible(page, selectors)
    if not el:
        return False
    try:
        el.click()
        el.fill("")
        el.fill(str(value))
        return True
    except Exception:
        try:
            el.fill(str(value))
            return True
        except Exception:
            return False


def select_option(page, selectors, value) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if not loc.count():
                continue
            loc.select_option(str(value))
            return True
        except Exception:
            continue
        try:
            loc = page.locator(sel).first
            loc.select_option(label=str(value))
            return True
        except Exception:
            continue
    return False


def captcha_visible(page) -> bool:
    """A real challenge, not the 'protected by reCAPTCHA' footer every page has.

    Spotify runs *invisible* reCAPTCHA enterprise: its anchor frame is loaded on
    every signup page and blocks nothing. Only the visible challenge counts —
    the bframe (recaptcha), an arkose/funcaptcha box, or an actual prompt.
    """
    if has_text(page, *CHALLENGE_TEXT_HINTS):
        return True

    for frame in page.frames:
        url = (frame.url or "").lower()
        if "recaptcha" in url and "bframe" not in url:
            continue                       # invisible anchor — ignore
        if not any(k in url for k in CHALLENGE_FRAME_HINTS):
            continue
        try:
            box = frame.locator("body").first.bounding_box()
            if box and box["width"] > 120 and box["height"] > 120:
                return True
        except Exception:
            continue

    for sel in ("iframe[title*='hallenge' i]", "div.g-recaptcha",
                "div[class*='hcaptcha']", "#arkose", "iframe[src*='arkose']",
                "iframe[src*='bframe']"):
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                box = loc.bounding_box()
                if box and box["width"] > 120 and box["height"] > 120:
                    return True
        except Exception:
            continue
    return False


def find_qr(page, selectors=(
    "img[alt*='QR' i]",
    "img[src*='qr' i]",
    "canvas",
    "svg[class*='qr' i]",
    "div[class*='qr' i]",
)):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                box = loc.bounding_box()
                if box and box["width"] > 80 and box["height"] > 80:
                    return loc
        except Exception:
            continue
    return None


def decode_qr(image_path: str) -> str | None:
    """OpenCV first (pure wheel, no external DLL), zbar as the fallback."""
    try:
        import cv2
        img = cv2.imread(image_path)
        if img is not None:
            detector = cv2.QRCodeDetector()
            data, _, _ = detector.detectAndDecode(img)
            if data:
                return data
    except Exception:
        pass

    try:
        from PIL import Image
        from pyzbar.pyzbar import decode as zbar_decode
        data = zbar_decode(Image.open(image_path))
        if data:
            return data[0].data.decode("utf-8", "replace")
    except Exception:
        pass
    return None
