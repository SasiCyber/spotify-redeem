"""test_approval.py — proof that approval is read from the account, not the QR page.

The failure this locks down: a real UPI scan is approved, Spotify's callback
lands, the subscription goes live — and Razorpay's QR pane never navigates.
Watching that pane for a "payment successful" string waits forever while the
account is already Premium.

Three things are proven here:

    1. read_plan_state() classifies a premium page, a free page, and a login
       bounce correctly (True / False / None)
    2. a job parked on an unchanging QR page still reaches `approved` and hands
       over credentials, because the account check fires on its own
    3. the QR page alone never declares success on its own

    python test_approval.py
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

import config
from worker import Job

# --- three mock subscription pages, shaped after the real wording -------------

PREMIUM = """<!doctype html><html><body>
<h1>Account</h1><h2>Your plan</h2>
<div>Spotify Premium</div>
<div>Premium Individual</div>
<div>Next payment: 12 Mar 2027</div>
<div>Renews on 12 Mar 2027</div>
<button>Change plan</button><button>Cancel subscription</button>
</body></html>"""

FREE = """<!doctype html><html><body>
<h1>Account</h1><h2>Your subscription</h2>
<div>Your plan</div>
<div>Free plan</div>
<div>Get Premium for ad-free listening</div>
<button>Explore Premium</button>
</body></html>"""

LOGIN = """<!doctype html><html><body>
<h1>Log in to Spotify</h1>
<input id="username"><button>Continue</button>
</body></html>"""

# --- the stuck QR page from the screenshot: UPI selected, QR up, nothing else --

STUCK_QR = """<!doctype html><html><body>
<h1>Checkout</h1>
<div>Offer applied</div>
<div>UPI (QR code)  selected</div>
<canvas width="300" height="300"></canvas>
<div>Scan this QR code with any UPI app</div>
<div>Waiting for confirmation…</div>
</body></html>"""


def serve(html: str, name: str) -> str:
    path = Path(tempfile.gettempdir()) / f"plan_{name}.html"
    path.write_text(html, encoding="utf-8")
    return path.as_uri()


def case_plan_state(pw) -> bool:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    job = Job("TESTTEST00", notify=lambda t, p=None: None)
    job.page = page
    job.ctx = ctx

    got = {}
    for name, html, expect in (("premium", PREMIUM, True),
                               ("free", FREE, False),
                               ("login", LOGIN, None)):
        page.goto(serve(html, name))
        page.wait_for_timeout(250)
        got[name] = job.read_plan_state(page)
        ok = got[name] is expect
        print(f"  [plan] {name:8} -> {got[name]!r} expect {expect!r} "
              f"{'ok' if ok else 'WRONG'}")

    b.close()
    return got["premium"] is True and got["free"] is False and got["login"] is None


def case_stuck_qr(pw) -> bool:
    """A parked QR page must still reach `approved` via the account check."""
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page.goto(serve(STUCK_QR, "stuck"))
    page.wait_for_timeout(250)

    seen = []

    def notify(text, photo=None):
        seen.append(text)

    job = Job("TESTTEST00", notify=notify, manual_payment=True)
    job.page = page
    job.ctx = ctx
    job.ident = {"email": "probe@example.com", "password": "pw", "name": "Probe"}
    job.result["state"] = "awaiting_approval"

    # the real check_premium_tab opens a tab; stub it so the test stays offline.
    # first poll says "still free", second says premium — exactly the lag seen live.
    calls = {"n": 0}

    def fake_check():
        calls["n"] += 1
        return True if calls["n"] >= 2 else False

    job.check_premium_tab = fake_check
    job.pause = lambda s: page.wait_for_timeout(150)

    original_wait = config.QR_WAIT_SECONDS
    original_poll = config.PREMIUM_POLL_SECONDS
    original_confirm = config.PREMIUM_CONFIRMATIONS
    config.QR_WAIT_SECONDS = 20
    config.PREMIUM_POLL_SECONDS = 0.3
    config.PREMIUM_CONFIRMATIONS = 2
    try:
        started = time.time()
        job.stage_approval()
        elapsed = time.time() - started
    finally:
        config.QR_WAIT_SECONDS = original_wait
        config.PREMIUM_POLL_SECONDS = original_poll
        config.PREMIUM_CONFIRMATIONS = original_confirm

    approved = job.result.get("state") in ("approved", "done")
    by_account = job.result.get("confirmed_by") == "account"
    handed_over = any(t.startswith("[8/8]") for t in seen)
    page_untouched = "payment successful" not in page.content().lower()

    print(f"  [stuck] state={job.result.get('state')} "
          f"by={job.result.get('confirmed_by')} polls={calls['n']} "
          f"creds_sent={handed_over} page_still_qr={page_untouched} "
          f"elapsed={elapsed:.1f}s")

    b.close()
    return approved and by_account and handed_over and page_untouched


def case_qr_page_is_not_truth(pw) -> bool:
    """The stuck page must never be read as 'approved' by itself."""
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page.goto(serve(STUCK_QR, "stuck2"))
    page.wait_for_timeout(250)

    job = Job("TESTTEST00", notify=lambda t, p=None: None)
    job.page = page
    job.ctx = ctx
    verdict = job.approved()
    print(f"  [stuck] approved() on a live QR page -> {verdict} "
          f"{'ok' if verdict is False else 'WRONG'}")
    b.close()
    return verdict is False


def case_single_true_no_release(pw) -> bool:
    """One premium reading must never be enough — it takes consecutive checks."""
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page.goto(serve(STUCK_QR, "stuck3"))
    page.wait_for_timeout(250)

    seen = []
    job = Job("TESTTEST00", notify=lambda t, p=None: seen.append(t),
              manual_payment=True)
    job.page = page
    job.ctx = ctx
    job.ident = {"email": "probe@example.com", "password": "pw", "name": "Probe"}
    job.result["state"] = "awaiting_approval"

    # exactly one True, then inconclusive forever
    calls = {"n": 0}

    def one_true():
        calls["n"] += 1
        return True if calls["n"] == 1 else None

    job.check_premium_tab = one_true
    job.pause = lambda s: page.wait_for_timeout(80)

    original = (config.QR_WAIT_SECONDS, config.PREMIUM_POLL_SECONDS,
                config.PREMIUM_CONFIRMATIONS)
    config.QR_WAIT_SECONDS = 2
    config.PREMIUM_POLL_SECONDS = 0.2
    config.PREMIUM_CONFIRMATIONS = 2
    try:
        job.stage_approval()
    finally:
        (config.QR_WAIT_SECONDS, config.PREMIUM_POLL_SECONDS,
         config.PREMIUM_CONFIRMATIONS) = original

    released = any(t.startswith("[8/8]") for t in seen)
    timed_out = job.result.get("state") == "approval_timeout"
    print(f"  [strikes] state={job.result.get('state')} "
          f"cred_sent={released} checks={calls['n']}")
    b.close()
    return timed_out and not released


def main():
    with sync_playwright() as pw:
        ok_plan = case_plan_state(pw)
        ok_stuck = case_stuck_qr(pw)
        ok_truth = case_qr_page_is_not_truth(pw)
        ok_strikes = case_single_true_no_release(pw)

    print()
    for name, ok in (("plan_state", ok_plan), ("stuck_qr_recovers", ok_stuck),
                     ("qr_page_not_truth", ok_truth),
                     ("single_true_no_release", ok_strikes)):
        print(f"{name}: {'PASS' if ok else 'FAIL'}")
    return 0 if all((ok_plan, ok_stuck, ok_truth, ok_strikes)) else 1


if __name__ == "__main__":
    sys.exit(main())
