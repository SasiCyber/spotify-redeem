"""signup.py — Spotify account creation, driven off the real DOM.

Recorded from the live /in-en/signup page:

    step 0   #username (email)                       -> button[data-testid=submit]
    step 1   #new-password                           -> same button
    step 2   #displayName, #year, select#month, #day,
             #gender_option_<male|female|...>        -> same button
    step 3   terms/consent checkboxes                -> same button

Two quirks drive the implementation:

* React drops trailing characters when a field is typed with `type()`; the
  value has to be inserted at once and `input`/`change` dispatched by hand.
* The submit button is always present and enabled, so "did it advance?" is
  answered by waiting for the next field, not by reading button state.
"""

from __future__ import annotations

import re
import time

import config
import ui

SUBMIT = "button[data-testid=submit]"
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def _force(page, selector: str, value: str) -> bool:
    """Insert the whole string then make React recompute its state."""
    try:
        el = page.locator(selector).first
        if not el.count():
            return False
        el.click()
        page.keyboard.insert_text(str(value))
        page.wait_for_timeout(350)
        el.evaluate("""n => {
            const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
            setter.call(n, n.value);
            n.dispatchEvent(new Event('input',  {bubbles: true}));
            n.dispatchEvent(new Event('change', {bubbles: true}));
            n.dispatchEvent(new Event('blur',   {bubbles: true}));
        }""")
        page.wait_for_timeout(300)
        return el.input_value() == str(value)
    except Exception:
        return False


def _submit(page, wait_ms: int = 4500):
    """Signup uses data-testid=submit; the accounts login form uses login-button."""
    for sel in (SUBMIT, "button[data-testid=login-button]",
                "button[type=submit]", "button:has-text('Continue')"):
        try:
            btn = page.locator(sel).first
            if btn.count() and btn.is_visible():
                btn.click(timeout=10000)
                page.wait_for_timeout(wait_ms)
                return
        except Exception:
            continue
    try:
        page.keyboard.press("Enter")
    except Exception:
        pass
    page.wait_for_timeout(wait_ms)


def _alerts(page) -> str:
    out = []
    try:
        for a in page.locator("[role=alert]").all()[:4]:
            t = (a.inner_text() or "").strip()
            if t:
                out.append(t)
    except Exception:
        pass
    return " | ".join(out)


def open_signup(page) -> bool:
    page.goto("https://www.spotify.com/in-en/signup",
              wait_until="domcontentloaded", timeout=45000)

    # Spotify sometimes serves the login page at /signup ("Welcome back").
    # Typing an address there starts a login, not a registration — so bounce
    # back onto the real signup form before touching any field.
    for _ in range(2):
        try:
            page.locator("#username").first.wait_for(state="visible", timeout=6000)
        except Exception:
            pass
        low = ui.body_text(page).lower()
        if "welcome back" in low or "log in to spotify" in low:
            moved = False
            try:
                link = page.get_by_text("Sign up", exact=True)
                for i in range(min(link.count(), 3)):
                    el = link.nth(i)
                    if el.is_visible():
                        el.click(timeout=4000)
                        moved = True
                        break
            except Exception:
                pass
            if not moved:
                page.goto("https://www.spotify.com/in-en/signup/",
                          wait_until="domcontentloaded", timeout=45000)
            try:
                page.locator("#username").first.wait_for(state="visible",
                                                         timeout=8000)
            except Exception:
                pass
            continue
        break

    try:
        page.locator("#username").first.wait_for(state="visible", timeout=15000)
        return True
    except Exception:
        return False


def login(page, email: str, password: str) -> bool:
    """Sign in to an account that already exists.

    Used as the recovery path when registration submits but the session does
    not stick — the account is real either way, so logging in is the cheap fix.

    Spotify's login defaults to an email OTP; the password field is behind a
    "Log in with a password" link, which is clicked here rather than waiting on
    a mailbox round-trip.
    """
    page.goto("https://accounts.spotify.com/en/login",
              wait_until="domcontentloaded", timeout=45000)
    try:
        page.locator("#username").first.wait_for(state="visible", timeout=10000)
    except Exception:
        return False

    if not _force(page, "#username", email):
        return False
    _submit(page, 900)

    # OTP screen -> switch to the password form
    try:
        if "enter the code" in ui.body_text(page).lower():
            link = page.get_by_text("Log in with a password", exact=False)
            if link.count():
                link.first.click(timeout=5000)
                page.wait_for_timeout(800)
    except Exception:
        pass

    pw_sel = "#password"
    try:
        page.locator(pw_sel).first.wait_for(state="visible", timeout=15000)
    except Exception:
        pw_sel = "input[type=password]"
        try:
            page.locator(pw_sel).first.wait_for(state="visible", timeout=8000)
        except Exception:
            return False

    if not _force(page, pw_sel, password):
        return False
    _submit(page, 1200)

    for _ in range(6):
        if signed_in(page):
            return True
        page.wait_for_timeout(1200)
    return False


def step_email(page, email: str, attempts: int = 3) -> bool:
    """Type the address, submit, and wait for the password field to appear."""
    for attempt in range(attempts):
        if not open_signup(page):
            continue
        if not _force(page, "#username", email):
            continue
        _submit(page)
        try:
            page.locator("#new-password").first.wait_for(state="visible", timeout=18000)
            return True
        except Exception:
            err = _alerts(page)
            if err:
                raise RuntimeError(f"email rejected: {err[:120]}")
            page.wait_for_timeout(2000)
    return False


def step_password(page, password: str) -> bool:
    if not _force(page, "#new-password", password):
        return False
    _submit(page, 800)
    try:
        page.locator("#displayName").first.wait_for(state="visible", timeout=18000)
        return True
    except Exception:
        raise RuntimeError(f"password step stuck: {_alerts(page) or 'no alert'}")


def step_profile(page, ident: dict) -> bool:
    _force(page, "#displayName", ident["name"])
    _force(page, "#year", str(ident["year"]))
    _force(page, "#day", f"{ident['day']:02d}")

    month = MONTHS[ident["month"] - 1]
    placed = False
    for how in ({"label": month}, {"value": str(ident["month"])},
                {"index": ident["month"]}):
        try:
            page.locator("select#month").select_option(**how)
            placed = True
            break
        except Exception:
            continue
    if not placed:
        raise RuntimeError("month select would not take a value")

    gender = (ident.get("gender") or "male").lower()
    chosen = False
    for opt in (f"#gender_option_{gender}", "#gender_option_male",
                "#gender_option_prefer_not_to_say"):
        for action in ("check", "click"):
            try:
                el = page.locator(opt).first
                if not el.count():
                    continue
                if action == "check":
                    el.check(force=True, timeout=2500)
                else:
                    el.click(force=True, timeout=2500)
                if el.is_checked():
                    chosen = True
                    break
            except Exception:
                continue
            if chosen:
                break
        if chosen:
            break

    # the radio input is visually hidden; the label carries the real hit area
    if not chosen:
        try:
            label = page.locator("label[for^=gender_option]").first
            label.click(timeout=2500)
            chosen = page.locator("input[name=gender]:checked").count() > 0
        except Exception:
            pass

    if not chosen:
        raise RuntimeError("gender radio would not check")

    page.wait_for_timeout(300)
    _submit(page, 1200)
    return True


def step_consent(page) -> bool:
    """Step 3 is terms: two opt-in checkboxes (marketing / data sharing).

    Both are optional and stay unticked — the T&C acceptance is implied by the
    Sign up button itself, so there is nothing to check, only to submit.
    """
    for cid in ("#checkbox-marketing", "#checkbox-privacy"):
        try:
            box = page.locator(cid).first
            if box.count() and box.is_checked():
                box.uncheck(force=True, timeout=2000)
        except Exception:
            pass

    page.wait_for_timeout(250)
    _submit(page, 1200)
    return True


def signed_in(page) -> bool:
    """Trust the account page, not the redirect."""
    if "/signup" in page.url or "login" in page.url:
        return False
    try:
        page.goto("https://www.spotify.com/in-en/account/overview/",
                  wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3000)
    except Exception:
        return False
    if "login" in page.url or "signup" in page.url:
        return False
    return ui.has_text(page, "account overview", "manage your account",
                       "subscription", "profile")


def create(page, ident: dict, notify=None) -> bool:
    """Full signup. Returns True when the session is authenticated."""

    def say(msg):
        if notify:
            notify(msg)
        print(msg, flush=True)

    # Spotify's invisible reCAPTCHA soft-blocks a busy IP for a minute or two and
    # simply refuses to advance the form. A pause and one more pass fixes it far
    # more often than a new email does. Backoff is configurable so the whole run
    # is not hostage to one refused step.
    backoff = getattr(config, "EMAIL_BACKOFF", (25, 50, 90))
    attempts = getattr(config, "SIGNUP_ATTEMPTS", 4)
    for attempt in range(attempts):
        if step_email(page, ident["email"]):
            break
        say(f"email step refused (attempt {attempt + 1}/{attempts}) "
            f"— pausing before retry")
        if attempt < attempts - 1:
            wait = backoff[attempt] if attempt < len(backoff) else backoff[-1]
            say(f"waiting {wait}s for the captcha to cool down")
            page.wait_for_timeout(int(wait * 1000))
    else:
        say("email step failed — Spotify never offered the password field")
        return False
    say(f"email accepted: {ident['email']}")

    if ui.captcha_visible(page):
        say("captcha on the password step")
        if not wait_captcha(page):
            return False

    step_password(page, ident["password"])
    say("password accepted")

    step_profile(page, ident)
    say("profile submitted")

    if ui.captcha_visible(page):
        say("captcha after profile")
        if not wait_captcha(page):
            return False

    step_consent(page)
    say("terms submitted")

    for _ in range(6):
        if signed_in(page):
            return True
        page.wait_for_timeout(1200)

    # registration submitted but the session did not stick — the account is
    # usually real, so try the front door before giving up
    say("no session after signup — trying to log in with the same credentials")
    if login(page, ident["email"], ident["password"]):
        return True
    return False


def wait_captcha(page, timeout: int = 300) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ui.captcha_visible(page):
            page.wait_for_timeout(1500)
            return True
        page.wait_for_timeout(4000)
    return False


if __name__ == "__main__":
    # live probe: run the whole thing and report each step
    import config
    import profile
    from playwright.sync_api import sync_playwright

    ident = profile.make()
    ident["email"] = "probe.delta9x7@gmail.com"
    print("identity:", ident)

    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True,
                               args=["--disable-blink-features=AutomationControlled"])
        ctx = b.new_context(user_agent=config.UA, locale="en-IN",
                            timezone_id="Asia/Kolkata",
                            viewport={"width": 1280, "height": 900})
        ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        ctx.set_default_timeout(20000)
        page = ctx.new_page()
        ok = create(page, ident)
        print("RESULT:", ok)
        for i in range(page.locator("input").count()):
            e = page.locator("input").nth(i)
            try:
                if e.is_visible():
                    print("   ", e.get_attribute("id"), e.get_attribute("type"))
            except Exception:
                pass
        print("text:", " ".join(ui.body_text(page).split())[:400])
        ui.dump(page, "signup_full", config.RECON_DIR)
        b.close()
