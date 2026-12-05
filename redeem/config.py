"""config.py — one place for every knob the redeem pipeline needs."""

import os
import sys
from pathlib import Path

# Windows consoles default to cp1252; Spotify serves ₹ and Hindi, so force UTF-8.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ---------------------------------------------------------------- telegram
# The token is never committed. It comes from the environment, or from a local
# .env file beside this one (which is gitignored). A missing token fails loudly
# rather than shipping a live bot credential into a repo.
def _read_env_file() -> dict:
    env_path = Path(__file__).resolve().parent / ".env"
    out = {}
    if env_path.exists():
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
        except Exception:
            pass
    return out


_FILE_ENV = _read_env_file()
BOT_TOKEN = os.getenv("SPOTIFY_BOT_TOKEN") or _FILE_ENV.get("SPOTIFY_BOT_TOKEN") or ""
CHAT_ID = int(os.getenv("SPOTIFY_CHAT_ID")
              or _FILE_ENV.get("SPOTIFY_CHAT_ID") or "0")

# ---------------------------------------------------------------- paths
BASE_DIR = Path(__file__).resolve().parent
OUT_DIR = BASE_DIR / "out"
RECON_DIR = BASE_DIR / "recon"
SHOT_DIR = BASE_DIR / "shots"
for _d in (OUT_DIR, RECON_DIR, SHOT_DIR):
    _d.mkdir(exist_ok=True)

ACCOUNTS = BASE_DIR / "accounts.jsonl"
CODES_FILE = BASE_DIR / "codes.txt"
STATE_FILE = BASE_DIR / "spotify_state.json"

# ---------------------------------------------------------------- endpoints
OFFER_TMPL = "https://www.spotify.com/in-en/ppt/swiggy3m/?code={}"
SIGNUP_URL = "https://www.spotify.com/in-en/signup"
ACCOUNT_URL = "https://www.spotify.com/in-en/account/overview/"
PLANS_URL = "https://www.spotify.com/in-en/account/subscription/"
CANCEL_URL = "https://www.spotify.com/in-en/account/cancel/"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36")

# ---------------------------------------------------------------- behaviour
# Spotify's invisible reCAPTCHA silently refuses headless Chromium from a
# warmed-up IP: the email step never advances and no error is shown. A real
# window scores fine, so headed is the default and headless is opt-in.
HEADLESS = os.getenv("SPOTIFY_HEADLESS", "0") == "1"
SLOW_MO = int(os.getenv("SPOTIFY_SLOW", "0"))
QR_WAIT_SECONDS = int(os.getenv("SPOTIFY_QR_WAIT", "600"))
CAPTCHA_WAIT_SECONDS = int(os.getenv("SPOTIFY_CAPTCHA_WAIT", "300"))
MAIL_TIMEOUT = int(os.getenv("SPOTIFY_MAIL_TIMEOUT", "90"))
BATCH_GAP = (2, 4)

# Retry backoff for a refused signup email step. The old fixed 20s/35s made a
# blocked run cost a full minute; these are shorter and the loop still gives the
# captcha time to cool down across three attempts.
EMAIL_BACKOFF = (int(os.getenv("SPOTIFY_BACKOFF_1", "15")),
                 int(os.getenv("SPOTIFY_BACKOFF_2", "30")))

# Attempts at the email step before the job gives up. Kept short on purpose:
# if the exit IP is in the wrong country the step will never pass, and retrying
# nine times just burns minutes. Three tries, then a clear failure.
SIGNUP_ATTEMPTS = int(os.getenv("SPOTIFY_SIGNUP_ATTEMPTS", "3"))

# The offer is India-only. A VPS in the Netherlands gets the NL storefront,
# where the voucher does not exist and the price is in euro. The page is
# checked before signup so a wrong-country exit fails in seconds instead of
# after three captcha retries.
EXPECT_CURRENCY = os.getenv("SPOTIFY_CURRENCY", "₹")

# Razorpay's QR pane often never navigates after a successful UPI approval —
# the merchant gets the callback, the browser just sits there. So approval is
# decided by the account itself, checked from a throwaway tab, not by whatever
# the payment page happens to be showing.
PREMIUM_POLL_SECONDS = int(os.getenv("SPOTIFY_PREMIUM_POLL", "15"))

# A page that NAMES a paid plan. Nothing weaker is allowed to count — the free
# subscription page also says "Your plan" and "Your subscription", so those two
# phrases are worthless as evidence and were the cause of a premature release.
PAID_STRONG = (
    "premium individual",
    "premium standard",
    "premium student",
    "premium duo",
    "premium family",
    "your plan is premium",
    "plan: premium",
    "spotify premium is active",
    "you are on premium",
    "you're on premium",
)

# Corroboration that a live paid plan exists.
PAID_SUPPORT = (
    "next payment",
    "next billing",
    "renews on",
    "renewal date",
    "change plan",
    "manage plan",
    "cancel subscription",
    "update payment",
)

# Any of these means the account is still free, whatever else the page says.
FREE_MARKERS = (
    "free plan",
    "your plan is free",
    "get premium",
    "try premium",
    "upgrade to premium",
    "explore premium",
    "premium for free",
    "plans & offers",
)

# How many consecutive "premium" verdicts are required before a release.
PREMIUM_CONFIRMATIONS = int(os.getenv("SPOTIFY_PREMIUM_CONFIRM", "2"))

# ------------------------------------------------------------------ addresses
# Spotify's Indian checkout will not reveal the payment methods until an
# address is saved, and the only field it demands is State/County. A state is
# enough: tax is computed from it, the rest of the form is optional.
IN_STATES = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh",
    "Goa", "Gujarat", "Haryana", "Himachal Pradesh", "Jharkhand", "Karnataka",
    "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram",
    "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu",
    "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
    "Andaman and Nicobar Islands", "Chandigarh", "Dadra and Nagar Haveli and Daman and Diu",
    "Delhi", "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
]

# Fallback street data for sheets that ask for more than a state.
IN_ADDRESS = {
    "line1": "12 Ashoka Road",
    "line2": "Near Metro Station",
    "city": "Bengaluru",
    "postal": "560001",
}

# Voucher shape proven against real codes: 10 chars, mixed case, digit optional.
CODE_RE = r"[A-Za-z0-9]{10}"
