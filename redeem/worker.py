"""worker.py â€” one Spotify trial redemption, offer link to credentials.

    python worker.py --code ZtfxStpy2F
    python worker.py --url "https://www.spotify.com/in-en/ppt/swiggy3m/?code=XXXX"

Stages, each with an evidence dump on failure:

    1/8  offer page accepted
    2/8  account created and signed in
    3/8  purchase sheet reached (valid code lands here; an invalid one bounces
         to /premium/?ref=checkout, which is how a dead link is detected)
    4/8  UPI chosen
    5/8  payment pane rendered
    6/8  QR captured + decoded  ->  sent for approval
    7/8  mandate approved
    8/8  credentials handed over
"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from datetime import datetime

import config
import profile
import signup
import ui
from tempmail import MailBox


class Job:
    def __init__(self, code: str, notify=None, headed: bool | None = None,
                 manual_payment: bool = True):
        self.code = code
        self.notify = notify or (lambda text, photo=None: print(text))
        self.headed = (not config.HEADLESS) if headed is None else headed
        self.manual_payment = manual_payment
        self.stop = threading.Event()
        self.check_now = threading.Event()
        self.awaiting = False
        self.release_lock = threading.Lock()
        self.creds_sent = False
        self.persisted = False
        self.identity_saved = False
        self.page = None
        self.ctx = None
        self.browser = None
        self.ident: dict = {}
        self.box: MailBox | None = None
        self.qr_path: str | None = None
        self.qr_payload: str | None = None
        self.result: dict = {"code": code, "state": "new"}

    # ------------------------------------------------------------------ util
    def say(self, stage: str, text: str = "", photo: str | None = None):
        msg = f"[{stage}] {text}".strip()
        self.notify(msg, photo)

    def pause(self, seconds: float):
        self.page.wait_for_timeout(int(seconds * 1000))

    def until(self, predicate, timeout: float = 20.0, poll: float = 0.25) -> bool:
        """Wait for a condition instead of sleeping a guessed duration.

        A fixed `pause(8)` costs 8 seconds whether the page was ready in one or
        not. Every sleep that exists purely to let a page settle is replaced by
        this, which returns the moment the condition holds and only pays the
        full timeout when something is genuinely wrong.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.stop.is_set():
                return False
            try:
                if predicate():
                    return True
            except Exception:
                pass
            self.page.wait_for_timeout(int(poll * 1000))
        return False

    def url_has(self, needle: str) -> bool:
        try:
            return needle in self.page.url.lower()
        except Exception:
            return False

    def text_has(self, *needles: str) -> bool:
        try:
            low = ui.body_text(self.page).lower()
        except Exception:
            return False
        return any(n in low for n in needles)

    def stopped(self) -> bool:
        return self.stop.is_set()

    def dump(self, name: str) -> str | None:
        _, png = ui.dump(self.page, name, config.SHOT_DIR)
        return png

    def fail(self, state: str, text: str, shot: str = "failed") -> dict:
        self.result["state"] = state
        self.say("!", f"{text}  [{state}]", self.dump(shot))
        return self.result

    # ------------------------------------------------------------- lifecycle
    def run(self) -> dict:
        from playwright.sync_api import sync_playwright

        try:
            self.box = MailBox().create()
        except Exception as e:
            return self.fail("mailbox_error", f"mailbox failed: {e}")

        self.ident = profile.make()
        self.ident["email"] = self.box.address
        self.say("1/8", f"code {self.code} â€” inbox {self.box.address}")

        with sync_playwright() as pw:
            self.browser = pw.chromium.launch(
                headless=not self.headed,
                slow_mo=config.SLOW_MO if self.headed else 0,
                args=["--disable-blink-features=AutomationControlled",
                      "--no-first-run", "--no-default-browser-check"],
            )
            self.ctx = self.browser.new_context(
                viewport={"width": 1280, "height": 900},
                locale="en-IN",
                timezone_id="Asia/Kolkata",
                permissions=["clipboard-read", "clipboard-write"],
            )
            self.ctx.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
            self.ctx.set_default_timeout(20000)
            self.page = self.ctx.new_page()

            try:
                self.stage_offer()
                if self.result["state"] in ("link_rejected", "stopped"):
                    return self.result

                if not self.region_ok():
                    return self.result

                self.stage_signup()
                if self.result["state"] in ("signup_failed", "stopped"):
                    return self.result

                # The credentials are worth more than the run. Write them down
                # the moment the account exists, so a crash, a restart or a
                # stuck payment page can never lose them again.
                self.persist_identity()

                self.stage_claim()
                if self.result["state"] in ("link_rejected", "no_checkout", "stopped"):
                    return self.result

                self.stage_address()
                if self.result["state"] in ("address_failed", "stopped"):
                    return self.result

                self.stage_upi()
                if self.result["state"] in ("no_upi", "stopped"):
                    return self.result

                self.stage_qr()
                if self.result["state"] in ("qr_missing", "stopped"):
                    return self.result

                self.stage_approval()
                self.stage_finish()

            except Exception as e:
                self.result["state"] = "error"
                self.result["error"] = str(e)
                self.fail("error", f"{type(e).__name__}: {str(e)[:200]}")
            finally:
                try:
                    self.ctx.storage_state(path=str(config.STATE_FILE))
                except Exception:
                    pass
                for closer in (self.ctx, self.browser):
                    try:
                        closer.close()
                    except Exception:
                        pass

        self.persist()
        return self.result

    # ---------------------------------------------------------------- stages
    def stage_offer(self):
        """Confirm the link renders the offer rather than an error page."""
        url = config.OFFER_TMPL.format(self.code)
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            self.say("1/8", f"offer load warn: {str(e)[:70]}")

        # wait for the offer to actually render instead of a flat 4s
        self.until(lambda: self.text_has("start free trial", "free trial", "3 months",
                                         "invalid", "expired", "no longer valid"),
                   timeout=12)
        ui.dismiss_notice(self.page)

        if ui.has_text(self.page, "invalid", "expired", "no longer valid",
                       "already been used", "not available in your"):
            self.result["state"] = "link_rejected"
            self.result["reason"] = self.rejection_reason()
            self.say("1/8", f"link rejected before signup â€” {self.result['reason']}"
                            " (no account burned)", self.dump("link_rejected"))
            return

        self.result["state"] = "link_ok"
        self.say("1/8", "offer page is up")

    def stage_signup(self):
        """Account creation with the login fallback baked into signup.create()."""
        if self.stopped():
            self.result["state"] = "stopped"
            return

        def relay(msg: str):
            photo = None
            if "captcha" in msg.lower():
                photo = self.dump("captcha")
            self.say("2/8", msg, photo)

        try:
            ok = signup.create(self.page, self.ident, notify=relay)
        except Exception as e:
            self.result["state"] = "signup_failed"
            self.say("2/8", f"signup error: {type(e).__name__}: {str(e)[:140]}",
                     self.dump("signup_error"))
            return

        if ok:
            self.result["state"] = "signed_up"
            self.say("2/8", f"account live: {self.ident['email']}")
            return

        self.result["state"] = "signup_failed"
        self.say("2/8", "account could not be authenticated â€” see the shot",
                 self.dump("not_logged_in"))

    def region_ok(self) -> bool:
        """Refuse to start a signup from the wrong country.

        The Swiggy voucher only exists in the Indian storefront. A VPS in the
        Netherlands gets the NL storefront, priced in euro, where the code means
        nothing — and the signup captcha refuses a wrong-region exit anyway.
        Checking the page's currency before the email step turns a three-minute
        captcha fight into a one-second, clearly-labelled failure.
        """
        try:
            low = ui.body_text(self.page).lower()
        except Exception:
            return True

        expect = getattr(config, "EXPECT_CURRENCY", "₹")
        if expect in low:
            return True

        wrong = [c for c in ("€", "£", "us$") if c in low]
        if not wrong:
            return True  # no currency signal — let the run try

        found = wrong[0]
        self.result["state"] = "wrong_region"
        self.result["reason"] = (f"exit IP is not in India — the offer page is "
                                 f"priced in {found!r}, so the voucher does not "
                                 f"exist here")
        self.say("1/8", f"WRONG REGION — page shows {found!r}, not {expect!r}. "
                        f"This VPS is outside India, so the Indian offer cannot "
                        f"load. Use an Indian connection or a residential IN "
                        f"proxy.",
                 self.dump("wrong_region"))
        return False

    def rejection_reason(self) -> str:
        """Name the actual rejection, not just 'rejected'.

        Spotify says different things for a dead code, an already-used one and a
        link that belongs to another market â€” and they mean very different next
        moves for whoever is holding the code.
        """
        try:
            low = ui.body_text(self.page).lower()
        except Exception:
            return "unreadable"

        table = (
            ("expired", "the code has expired"),
            ("no longer valid", "the code has expired"),
            ("already been used", "the code was already redeemed"),
            ("already used", "the code was already redeemed"),
            ("already been redeemed", "the code was already redeemed"),
            ("invalid", "the code is not recognised"),
            ("isn't valid", "the code is not recognised"),
            ("not available in your", "the offer is not available in this market"),
            ("not available in your country", "the offer is not available in this market"),
            ("something went wrong", "Spotify returned a generic checkout error"),
        )
        for needle, label in table:
            if needle in low:
                return label
        return "Spotify bounced to the generic Premium page"

    def stage_claim(self):
        """Open the offer again while signed in, then press Start Free Trial."""
        try:
            self.page.goto(config.OFFER_TMPL.format(self.code),
                           wait_until="domcontentloaded", timeout=45000)
        except Exception:
            pass
        self.until(lambda: self.text_has("start free trial", "free trial",
                                         "3 months"), timeout=12)
        ui.dismiss_notice(self.page)

        # wait for the CTA itself, then retry the click a couple of times — the
        # button is often rendered before it becomes clickable
        got_cta = self.until(
            lambda: self.page.locator("button:has-text('Start Free Trial')")
                              .first.is_visible(), timeout=12, poll=0.3)
        clicked = False
        for _ in range(3):
            if ui.click_button_by_text(self.page, "Start Free Trial"):
                clicked = True
                break
            self.pause(1.5)
            ui.dismiss_notice(self.page)

        if not clicked:
            self.result["state"] = "no_checkout"
            self.say("3/8", f"Start Free Trial was not present "
                            f"(visible={got_cta})", self.dump("no_cta"))
            return

        # the route change or the rejection banner â€” whichever lands first
        self.until(lambda: self.url_has("purchase") or self.url_has("checkout-error")
                   or self.text_has("state/county", "choose a state",
                                    "payment method", "address"),
                   timeout=20)
        url = self.page.url

        # A dead voucher bounces to the generic Premium page with checkout-error.
        if "checkout-error" in url or ("/premium/" in url and "purchase" not in url):
            reason = self.rejection_reason()
            self.result["state"] = "link_rejected"
            self.result["reason"] = reason
            self.say("3/8", f"code rejected â€” {reason}",
                     self.dump("code_rejected"))
            return

        if self.until(lambda: self.url_has("purchase") or self.has_payment_surface(),
                      timeout=15):
            self.result["state"] = "checkout"
            self.say("3/8", "purchase sheet open")
            return

        self.result["state"] = "no_checkout"
        self.say("3/8", "no purchase sheet appeared", self.dump("no_checkout"))

    def stage_address(self):
        """Indian checkout hides every payment method behind a saved address.

        The only mandatory field is State/County, so one state selection plus
        Save Address unlocks the payment pane.
        """
        if self.stopped():
            self.result["state"] = "stopped"
            return

        if not self.address_section_present():
            self.say("3b/8", "no address step on this checkout")
            return

        state = random.choice(config.IN_STATES)
        self.say("3b/8", f"saving an address in {state}")

        if not self.pick_state(state):
            self.result["state"] = "address_failed"
            self.say("3b/8", "could not select a state",
                     self.dump("state_failed"))
            return

        self.fill_optional_address_fields()

        if not self.click_save_address():
            self.result["state"] = "address_failed"
            self.say("3b/8", "Save Address did not go through",
                     self.dump("address_save_failed"))
            return

        self.result["state"] = "address_saved"
        self.result["state_name"] = state

        # the payment pane renders only after the address sticks
        deadline = time.time() + 45
        while time.time() < deadline:
            if self.stopped():
                self.result["state"] = "stopped"
                return
            if self.payment_methods_visible():
                self.say("3b/8", "address saved â€” payment methods unlocked")
                self.result["state"] = "checkout"
                return
            self.pause(0.5)

        self.result["state"] = "address_failed"
        self.say("3b/8", "address saved but the payment pane never appeared",
                 self.dump("payment_locked"))

    def stage_upi(self):
        if ui.dismiss_notice(self.page):
            self.pause(1)

        # the payment list can take a beat to render after the address saves
        self.until(self.payment_methods_visible, timeout=20, poll=0.5)

        if not self.select_upi():
            self.say("4/8", "UPI row not found", self.dump("no_upi"))
            self.result["state"] = "no_upi"
            return

        self.result["state"] = "upi_selected"
        self.say("4/8", "UPI (QR code) selected")

        # selecting the method unlocks Summary and the Complete purchase button
        self.until(lambda: self.text_has("complete purchase", "complete order"),
                   timeout=10, poll=0.3)
        clicked = self.click_pay()
        if clicked:
            self.say("5/8", f"pressed {clicked!r}")
            self.until(lambda: self.adopt_popup()
                       or self.text_has("scan", "qr code", "upi id", "waiting"),
                       timeout=20, poll=0.5)
            if self.adopt_popup():
                self.say("5/8", "payment sheet opened in its own tab")
        else:
            self.say("5/8", "Complete purchase not found yet â€” QR check will retry")

    def select_upi(self) -> bool:
        """Spotify renders payment methods as radio rows, not buttons.

        Clicking the text does nothing â€” the radio, or its label, has to be the
        target. Three shapes are handled: a real radio, a label wrapping one,
        and a clickable row that only looks like a radio.
        """
        # 1. a radio whose surrounding text mentions UPI
        try:
            radios = self.page.locator("input[type=radio]")
            for i in range(radios.count()):
                r = radios.nth(i)
                try:
                    if not r.is_visible():
                        continue
                    blob = r.evaluate(
                        "n => (n.closest('label') || n.parentElement?.parentElement "
                        "|| n.parentElement)?.innerText || ''")
                except Exception:
                    continue
                if "upi" not in (blob or "").lower():
                    continue
                try:
                    r.check(force=True, timeout=4000)
                except Exception:
                    try:
                        r.click(force=True, timeout=4000)
                    except Exception:
                        continue
                if r.is_checked():
                    return True
        except Exception:
            pass

        # 2. a label whose text is the UPI row
        for sel in ("label:has-text('UPI')", "label:has-text('QR code')",
                    "div[role=radio]:has-text('UPI')"):
            try:
                lab = self.page.locator(sel).first
                if lab.count() and lab.is_visible():
                    lab.click(timeout=5000)
                    self.pause(1)
                    if self.page.locator("input[type=radio]:checked").count():
                        return True
            except Exception:
                continue

        # 3. last resort â€” the old text click, then verify something got checked
        self.click_anywhere("upi")
        self.pause(1)
        try:
            return self.page.locator("input[type=radio]:checked").count() > 0
        except Exception:
            return False

    def click_pay(self) -> str | None:
        """The control that turns a chosen method into a payment request.

        On the Indian checkout the real button is **Complete purchase** â€” it sits
        at the bottom of the Summary card and only appears once a method radio is
        checked. 'Confirm'/'Continue' are matched later because they hit other
        controls on the page (cookie notices, plan editors) and cost a step.
        """
        labels = ("complete purchase", "complete order", "pay now", "pay",
                  "start subscription", "subscribe", "buy now",
                  "confirm payment", "continue", "confirm")
        for label in labels:
            for sel in (f"button:has-text('{label}')",
                        f"button[type=submit]:has-text('{label}')",
                        f"a:has-text('{label}')"):
                try:
                    btn = self.page.locator(sel).first
                    if not (btn.count() and btn.is_visible() and btn.is_enabled()):
                        continue
                    # never press a label that is inside a hidden summary card
                    box = btn.bounding_box()
                    if not box or box["height"] < 8:
                        continue
                    text = (btn.inner_text() or "").strip()
                    btn.click(timeout=9000)
                    return text[:40] or label
                except Exception:
                    continue
        for label in labels:
            got = self.click_anywhere(label)
            if got:
                return got
        return None

    def adopt_popup(self) -> bool:
        """Razorpay can open its own tab â€” take it over when that happens."""
        try:
            pages = self.ctx.pages
        except Exception:
            return False
        if len(pages) <= 1:
            return False
        newest = pages[-1]
        try:
            url = (newest.url or "").lower()
        except Exception:
            return False
        if any(k in url for k in ("razorpay", "checkout", "payment", "upi", "pay")):
            try:
                newest.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            self.page = newest
            return True
        return False

    def stage_qr(self):
        deadline = time.time() + 150
        pressed = 0
        while time.time() < deadline:
            if self.stopped():
                self.result["state"] = "stopped"
                return

            if self.adopt_popup():
                self.say("6/8", "payment sheet is in its own tab")

            self.qr_path = self.capture_qr()
            if self.qr_path:
                break

            low = ui.body_text(self.page).lower()
            if "upi id" in low and "scan" not in low:
                # the sheet wants an id instead of a scan â€” report it, do not guess
                self.result["state"] = "qr_missing"
                self.say("6/8", "the sheet is asking for a UPI ID rather than "
                                "showing a QR", self.dump("wants_upi_id"))
                return

            # Complete purchase only fires once a method is checked â€” retry it
            # twice, then stop hammering the button.
            if pressed < 2:
                clicked = self.click_pay()
                if clicked:
                    self.say("6/8", f"pressed {clicked!r} again")
                    pressed += 1
                    self.pause(4)
                    continue

            self.pause(1.5)

        if not self.qr_path:
            self.result["state"] = "qr_missing"
            self.say("6/8", "no QR rendered â€” the sheet may want a UPI id instead",
                     self.dump("no_qr"))
            return

        self.qr_payload = ui.decode_qr(self.qr_path) or self.upi_link_from_dom()

        caption = "scan to approve the mandate"
        if self.qr_payload:
            caption += f"\n`{self.qr_payload[:400]}`"
        self.say("6/8", caption, self.qr_path)
        self.result["state"] = "awaiting_approval"

    def stage_approval(self):
        """Wait for the mandate, but decide it from the account, not the page.

        Razorpay's QR pane very often stays exactly where it is after a
        successful UPI approval: the merchant callback lands, the subscription
        goes live, and the browser never navigates. Watching that page for a
        "payment successful" string means waiting for something that will never
        arrive while the account is already Premium.

        So the authority is the account itself. Every PREMIUM_POLL_SECONDS a
        throwaway tab opens the subscription page and asks. The QR page is only
        ever a fast path.
        """
        if self.result["state"] != "awaiting_approval" or not self.manual_payment:
            return

        self.say("7/8", "waiting for the mandate â€” I will check the account "
                        "itself, the page may not move")
        self.awaiting = True

        deadline = time.time() + config.QR_WAIT_SECONDS
        next_poll = 0.0
        polls = 0
        strikes = 0

        while time.time() < deadline:
            if self.stopped():
                self.result["state"] = "stopped"
                self.awaiting = False
                return

            # someone can force a check from the bot at any time
            if self.check_now.is_set():
                self.check_now.clear()
                next_poll = 0.0

            if self.approved():
                self.result["state"] = "approved"
                self.result["confirmed_by"] = "page"
                self.awaiting = False
                self.say("7/8", "mandate approved â€” subscription active",
                         self.dump("approved"))
                self.release()
                return

            if time.time() >= next_poll:
                next_poll = time.time() + config.PREMIUM_POLL_SECONDS
                polls += 1
                verdict = self.check_premium_tab()
                if verdict is True:
                    strikes += 1
                    self.say("7/8", f"premium on check {strikes}/"
                                    f"{config.PREMIUM_CONFIRMATIONS}")
                    if strikes >= config.PREMIUM_CONFIRMATIONS:
                        self.result["state"] = "approved"
                        self.result["confirmed_by"] = "account"
                        self.awaiting = False
                        self.say("7/8", f"mandate approved â€” account is Premium "
                                        f"(poll {polls})", self.dump("approved"))
                        self.release()
                        return
                elif verdict is False:
                    if strikes:
                        self.say("7/8", "back to free on recheck â€” not "
                                        "releasing")
                    strikes = 0
                    if polls % 4 == 1:
                        self.say("7/8", f"still free on poll {polls} â€” if you "
                                        f"have approved, give it a moment")
                else:
                    # inconclusive: never a release, never a reset
                    if polls % 4 == 1:
                        self.say("7/8", f"poll {polls} inconclusive â€” waiting")
            self.pause(2)

        self.awaiting = False

        # last chance before declaring a timeout â€” the callback can lag
        verdict = self.check_premium_tab()
        if verdict is True:
            self.result["state"] = "approved"
            self.result["confirmed_by"] = "account"
            self.say("7/8", "approved on the final check", self.dump("approved"))
            self.release()
            return

        self.result["state"] = "approval_timeout"
        self.say("7/8", "approval window closed and the account is still free â€” "
                        "nothing was charged. The account is kept; /check "
                        "re-tests it any time.",
                 self.dump("approval_timeout"))

    def check_premium_tab(self) -> bool | None:
        """Ask the account, from a separate tab so the checkout stays intact.

        True  â€” subscription is live
        False â€” account is still on the free tier
        None  â€” could not tell (page failed, not signed in, ambiguous)
        """
        probe = None
        try:
            probe = self.ctx.new_page()
            probe.goto(config.PLANS_URL, wait_until="domcontentloaded",
                       timeout=45000)
            probe.wait_for_timeout(3500)
            return self.read_plan_state(probe)
        except Exception:
            return None
        finally:
            if probe is not None:
                try:
                    probe.close()
                except Exception:
                    pass

    def read_plan_state(self, page) -> bool | None:
        """Classify the subscription page: premium, free, or unreadable.

        Deliberately strict. The free account's subscription page also carries
        the headings "Your plan" and "Your subscription", so treating those as
        evidence released credentials while a QR was still unscanned. A paid
        verdict now requires a phrase that names a paid plan.
        """
        try:
            url = (page.url or "").lower()
        except Exception:
            url = ""
        if any(k in url for k in ("login", "signin", "sign-in")):
            return None

        try:
            low = ui.body_text(page).lower()
        except Exception:
            return None
        if len(low) < 40:
            return None

        # free tier wins over everything â€” the page can advertise Premium loudly
        if any(k in low for k in config.FREE_MARKERS):
            return False

        named_plan = any(k in low for k in config.PAID_STRONG)
        corroborated = any(k in low for k in config.PAID_SUPPORT)

        if named_plan and corroborated:
            return True
        if named_plan:
            # names a plan but shows no billing detail â€” not enough to release
            return None
        return None

    def force_check(self) -> bool | None:
        """Called from the bot: verify right now, whatever the stage."""
        verdict = self.check_premium_tab()
        if verdict is True:
            self.result["state"] = "approved"
            self.result["confirmed_by"] = "account"
            self.check_now.set()
        return verdict

    def release(self):
        """Hand over the credentials once, from whichever thread got here first."""
        with self.release_lock:
            if self.creds_sent:
                return
            self.creds_sent = True
        self.result["state"] = "approved"
        self.stage_finish()

    def stage_finish(self):
        if self.result["state"] != "approved":
            return

        # prefer the account truth; fall back to the plans page wording
        verdict = self.check_premium_tab()
        self.result["plan_seen"] = bool(verdict)

        self.result["state"] = "done"
        self.say("8/8",
                 f"email: {self.ident['email']}\n"
                 f"pass : {self.ident['password']}\n"
                 f"name : {self.ident['name']}\n"
                 f"cancel: {config.CANCEL_URL}",
                 self.dump("premium_confirmed"))

        # The mandate can still be settling on the UPI side; pulling the browser
        # down the instant the account reads Premium has killed a scan before.
        self.pause(10)
        self.persist()

    # --------------------------------------------------------------- helpers
    def address_section_present(self) -> bool:
        low = ui.body_text(self.page).lower()
        return ("state/county" in low or "choose a state" in low
                or ("address" in low and "save address" in low))

    def payment_methods_visible(self) -> bool:
        low = ui.body_text(self.page).lower()
        if "save address" in low and "state/county" in low and "upi" not in low:
            return False
        return any(k in low for k in ("payment method", "upi", "card", "netbanking",
                                      "pay now", "order summary"))

    def pick_state(self, state: str) -> bool:
        """Native select, custom listbox, or a searchable combobox â€” all three."""
        # 1. a real <select> carrying state options
        try:
            for i in range(self.page.locator("select").count()):
                sel = self.page.locator("select").nth(i)
                if not sel.is_visible():
                    continue
                try:
                    texts = sel.locator("option").all_inner_texts()
                except Exception:
                    texts = []
                hit = next((t for t in texts if state.lower() in t.lower()), None)
                if hit:
                    sel.select_option(label=hit)
                    self.pause(1)
                    return True
                if len(texts) > 3:
                    sel.select_option(index=random.randint(1, len(texts) - 1))
                    self.pause(1)
                    return True
        except Exception:
            pass

        # 2. custom dropdown: open the trigger, then click an option
        trigger = self.find_state_trigger()
        if trigger is None:
            return False
        try:
            trigger.click(timeout=6000)
            self.pause(1.2)
        except Exception:
            try:
                trigger.evaluate("n => n.click()")
                self.pause(1.2)
            except Exception:
                return False

        for sel in ("[role=option]", "li", "div[role=listitem]",
                    "ul li", "[data-testid*=option]"):
            try:
                opts = self.page.locator(sel).all()
            except Exception:
                continue
            labels = []
            for o in opts:
                try:
                    if o.is_visible():
                        t = (o.inner_text() or "").strip()
                        if t:
                            labels.append((t, o))
                except Exception:
                    continue
            if not labels:
                continue
            match = next((o for t, o in labels if state.lower() == t.lower()), None)
            if match is None:
                match = next((o for t, o in labels if state.lower() in t.lower()), None)
            if match is None:
                match = random.choice([o for t, o in labels if 2 < len(t) < 40])
            try:
                match.click(timeout=5000)
                self.pause(1)
                return True
            except Exception:
                continue
        return False

    def find_state_trigger(self):
        """The 'Choose a state' control â€” button, combobox, or clickable div."""
        for sel in ("select[name*=state i]", "button:has-text('hoose a state')",
                    "button:has-text('tate')",
                    "[role=combobox]",
                    "div:has-text('Choose a state')"):
            try:
                loc = self.page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                continue
        try:
            loc = self.page.get_by_text("Choose a state", exact=False)
            for i in range(min(loc.count(), 4)):
                el = loc.nth(i)
                if el.is_visible():
                    owner = el.locator("xpath=ancestor::*[@role='combobox' or "
                                       "self::button or self::select][1]")
                    return owner.first if owner.count() else el
        except Exception:
            pass
        return None

    def fill_optional_address_fields(self):
        """Fill whatever else the form happens to want, never blocking on it."""
        tries = (
            ('input[name*=address i]', config.IN_ADDRESS["line1"]),
            ('input[placeholder*=ddress i]', config.IN_ADDRESS["line1"]),
            ('input[name*=city i]', config.IN_ADDRESS["city"]),
            ('input[placeholder*=ity i]', config.IN_ADDRESS["city"]),
            ('input[name*=pincode i]', config.IN_ADDRESS["postal"]),
            ('input[name*=postal i]', config.IN_ADDRESS["postal"]),
            ('input[name*=zip i]', config.IN_ADDRESS["postal"]),
        )
        for sel, value in tries:
            try:
                el = self.page.locator(sel).first
                if el.count() and el.is_visible() and not el.input_value():
                    el.click()
                    self.page.wait_for_timeout(150)
                    self.page.keyboard.insert_text(value)
                    self.page.wait_for_timeout(250)
            except Exception:
                continue

    def click_save_address(self) -> bool:
        for sel in ("button:has-text('Save Address')",
                    "button:has-text('Save address')",
                    "button:has-text('Save')",
                    "button[type=submit]"):
            try:
                btn = self.page.locator(sel).first
                if btn.count() and btn.is_visible() and btn.is_enabled():
                    btn.click(timeout=8000)
                    self.pause(4)
                    return True
            except Exception:
                continue
        return False

    def has_payment_surface(self) -> bool:
        low = ui.body_text(self.page).lower()
        if any(k in low for k in ("payment method", "pay with", "upi", "card number",
                                  "netbanking", "order summary")):
            return True
        for frame in self.page.frames:
            u = (frame.url or "").lower()
            if any(k in u for k in ("razorpay", "checkout", "payments")):
                return True
        return False

    def click_anywhere(self, label: str) -> str | None:
        """Try the page, then every frame â€” payment sheets live in iframes."""
        if ui.click_text(self.page, [label]):
            return f"page:{label}"
        for frame in self.page.frames:
            if frame == self.page.main_frame:
                continue
            try:
                loc = frame.get_by_text(label, exact=False)
                for i in range(min(loc.count(), 3)):
                    el = loc.nth(i)
                    if el.is_visible():
                        el.click(timeout=3000)
                        return f"frame:{label}"
            except Exception:
                continue
        return None

    def capture_qr(self) -> str | None:
        path = config.SHOT_DIR / f"qr_{datetime.now():%H%M%S}.png"
        loc = ui.find_qr(self.page)
        if loc is not None:
            try:
                loc.screenshot(path=str(path))
                return str(path)
            except Exception:
                pass

        # QR can live in the page, in a payment iframe, or in a tab Razorpay
        # opened. Collect every candidate across every page in the context.
        targets = []
        try:
            pages = list(self.ctx.pages)
        except Exception:
            pages = [self.page]

        for pg in pages:
            for frame in pg.frames:
                for sel in ("canvas", "img", "svg", "div[class*='qr' i]",
                            "[class*='qr'] canvas", "img[alt*='QR' i]"):
                    try:
                        locs = frame.locator(sel)
                        for i in range(min(locs.count(), 30)):
                            el = locs.nth(i)
                            if not el.is_visible():
                                continue
                            box = el.bounding_box()
                            if not box or box["width"] < 120 or box["height"] < 120:
                                continue
                            ratio = box["width"] / max(box["height"], 1)
                            if 0.75 <= ratio <= 1.33:
                                targets.append((box["width"] * box["height"], el))
                    except Exception:
                        continue

        targets.sort(key=lambda t: t[0], reverse=True)
        for _, el in targets[:5]:
            try:
                el.screenshot(path=str(path))
                return str(path)
            except Exception:
                continue
        return None

    def upi_link_from_dom(self) -> str | None:
        for frame in self.page.frames:
            try:
                links = frame.locator("a[href^='upi:']").all()
                for el in links:
                    href = el.get_attribute("href")
                    if href:
                        return href
            except Exception:
                continue
        try:
            html = self.page.content()
            m = re.search(r"upi://[^\s\"'<>]+", html)
            if m:
                return m.group(0)
        except Exception:
            pass
        return None

    def wait_captcha_clear(self) -> bool:
        self.say("?", "captcha up â€” solve it in the browser window", self.dump("captcha"))
        deadline = time.time() + config.CAPTCHA_WAIT_SECONDS
        while time.time() < deadline:
            if self.stopped():
                return False
            if not ui.captcha_visible(self.page):
                self.pause(2)
                return True
            self.pause(5)
        return False

    def approved(self) -> bool:
        """Fast path only â€” a page that says so outright.

        The authoritative check is check_premium_tab(); this exists purely so a
        page that does navigate is noticed immediately instead of on the next
        poll.
        """
        try:
            low = ui.body_text(self.page).lower()
            url = self.page.url.lower()
        except Exception:
            return False

        if any(k in low for k in ("you're on premium", "you are on premium",
                                  "your subscription is active", "premium is active",
                                  "payment successful", "payment received",
                                  "thank you for subscribing",
                                  "subscription confirmed")):
            return True
        return any(k in url for k in ("/success", "status=ok", "checkout/complete",
                                      "payment-success", "order/success"))

    def persist_identity(self):
        """Record the account as soon as it exists, before any payment risk."""
        if self.code.startswith("TEST") or self.identity_saved:
            return
        self.identity_saved = True
        self.write_row("account_created", overwrite_state=False)

    def persist(self):
        if self.persisted:
            return
        self.persisted = True
        # offline tests drive real Job methods â€” never let them into the ledger
        if self.code.startswith("TEST"):
            return
        self.write_row(self.result.get("state"))

    def write_row(self, state: str | None, overwrite_state: bool = True):
        row = {
            "code": self.code,
            "email": self.ident.get("email"),
            "password": self.ident.get("password"),
            "name": self.ident.get("name"),
            "mail_password": self.box.password if self.box else None,
            "state_name": self.result.get("state_name"),
            "state": state,
            "confirmed_by": self.result.get("confirmed_by"),
            "reason": self.result.get("reason"),
            "qr": self.qr_path,
            "payload": self.qr_payload,
            "created": datetime.now().isoformat(timespec="seconds"),
        }
        try:
            with config.ACCOUNTS.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            with config.CODES_FILE.open("a", encoding="utf-8") as f:
                f.write(f"{self.code}|{row['email']}|{state}\n")
        except Exception as e:
            print(f"persist failed: {e}")


def verify_account(email: str, password: str, headed: bool | None = None,
                   notify=None) -> dict:
    """Sign in to an account from scratch and report whether it is Premium.

    The bot uses this when no job is live â€” the browser from the original run is
    gone, but the account is not. Approving a mandate after the QR window closed
    still activates the subscription, so this is how it gets confirmed and the
    credentials handed over.

    Returns {"signed_in": bool, "premium": bool|None, "shot": str|None}.
    """
    from playwright.sync_api import sync_playwright

    def say(msg):
        if notify:
            notify(msg)

    out = {"signed_in": False, "premium": None, "shot": None}
    headed = (not config.HEADLESS) if headed is None else headed

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=not headed,
            slow_mo=config.SLOW_MO if headed else 0,
            args=["--disable-blink-features=AutomationControlled",
                  "--no-first-run", "--no-default-browser-check"],
        )
        ctx = browser.new_context(viewport={"width": 1280, "height": 900},
                                  locale="en-IN", timezone_id="Asia/Kolkata")
        ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        ctx.set_default_timeout(20000)
        page = ctx.new_page()

        try:
            if not signup.login(page, email, password):
                say("could not sign in with the stored credentials")
                out["shot"] = ui.dump(page, "verify_login_failed",
                                      config.SHOT_DIR)[1]
                return out

            out["signed_in"] = True
            say("signed in")

            sp = ctx.new_page()
            try:
                sp.goto(config.PLANS_URL, wait_until="domcontentloaded",
                        timeout=45000)
                sp.wait_for_timeout(4000)
                probe = Job("VERIFY0000", notify=lambda t, p=None: None)
                probe.page = sp
                probe.ctx = ctx
                out["premium"] = probe.read_plan_state(sp)
                out["shot"] = ui.dump(sp, "verify_plan", config.SHOT_DIR)[1]
            finally:
                try:
                    sp.close()
                except Exception:
                    pass
        except Exception as e:
            say(f"verify error: {type(e).__name__}: {str(e)[:120]}")
        finally:
            for closer in (ctx, browser):
                try:
                    closer.close()
                except Exception:
                    pass

    return out


def probe_code(code: str, email: str, password: str, headed: bool | None = None,
               notify=None) -> dict:
    """Check what Spotify says about a code, reusing an account we already own.

    No new account is burned: it logs in with stored credentials, opens the
    offer, presses the CTA, and reports the rejection reason if there is one.
    Returns {"signed_in": bool, "accepted": bool, "reason": str|None,
             "reached": str, "shot": str|None}.
    """
    from playwright.sync_api import sync_playwright

    def say(msg):
        if notify:
            notify(msg)

    out = {"signed_in": False, "accepted": False, "reason": None,
           "reached": "", "shot": None}
    headed = (not config.HEADLESS) if headed is None else headed

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=not headed,
            slow_mo=config.SLOW_MO if headed else 0,
            args=["--disable-blink-features=AutomationControlled",
                  "--no-first-run", "--no-default-browser-check"],
        )
        ctx = browser.new_context(viewport={"width": 1280, "height": 900},
                                  locale="en-IN", timezone_id="Asia/Kolkata")
        ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        ctx.set_default_timeout(20000)
        page = ctx.new_page()

        try:
            if not signup.login(page, email, password):
                say("could not sign in to reuse an account")
                out["shot"] = ui.dump(page, "probe_login_failed",
                                      config.SHOT_DIR)[1]
                return out
            out["signed_in"] = True
            say("signed in")

            page.goto(config.OFFER_TMPL.format(code),
                      wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(4000)
            ui.dismiss_notice(page)
            page.wait_for_timeout(1000)

            if ui.has_text(page, "invalid", "expired", "no longer valid",
                           "already been used", "not available in your"):
                probe = Job(code, notify=lambda t, p=None: None)
                probe.page = page
                out["reason"] = probe.rejection_reason()
                out["reached"] = page.url
                out["shot"] = ui.dump(page, "probe_rejected",
                                      config.SHOT_DIR)[1]
                say(f"rejected: {out['reason']}")
                return out

            say("offer page rendered without a rejection â€” pressing the CTA")
            ui.click_button_by_text(page, "Start Free Trial")
            page.wait_for_timeout(9000)
            out["reached"] = page.url

            if "purchase" in page.url.lower():
                out["accepted"] = True
                say("code accepted â€” the purchase sheet opened")
            else:
                probe = Job(code, notify=lambda t, p=None: None)
                probe.page = page
                out["reason"] = probe.rejection_reason()
                say(f"no purchase sheet: {out['reason']}")

            out["shot"] = ui.dump(page, "probe_result", config.SHOT_DIR)[1]
        except Exception as e:
            say(f"probe error: {type(e).__name__}: {str(e)[:120]}")
        finally:
            for closer in (ctx, browser):
                try:
                    closer.close()
                except Exception:
                    pass

    return out


def main():
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--code")
    ap.add_argument("--url")
    ap.add_argument("--headed", action="store_true", default=None)
    ap.add_argument("--no-approval", action="store_true",
                    help="stop at the QR instead of waiting for a scan")
    args = ap.parse_args()

    raw = args.code or args.url
    if not raw:
        ap.error("give --code XXXXXXXXXX or --url <offer url>")
    m = re.search(r"code=([A-Za-z0-9]{10})", raw) or re.fullmatch(
        r"\s*([A-Za-z0-9]{10})\s*", raw)
    code = m.group(1) if m else None
    if not code:
        ap.error("no 10-character code in that value")

    job = Job(code, headed=args.headed if args.headed else None,
              manual_payment=not args.no_approval)
    out = job.run()
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
