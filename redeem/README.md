# Spotify trial redemptor

Turns a Swiggy → Spotify 3-month offer link into a live Premium Standard trial,
driven from Telegram.

## What it does

1. takes a redeem link (or a bare 10-char voucher code)
2. creates a fresh Spotify account on a throwaway inbox
3. opens the offer, presses **Start Free Trial**
4. **saves an Indian address** — the checkout hides every payment method until
   State/County is filled and Save Address is pressed
5. picks **UPI**, captures the autopay QR, decodes the `upi://` intent
6. sends QR + intent to Telegram so you can scan and approve
7. on approval, sends the email and password back

## Run

```powershell
python -m pip install playwright pyTelegramBotAPI pillow opencv-python-headless
python -m playwright install chromium
```

Create `.env` beside `config.py` (it is gitignored):

```
SPOTIFY_BOT_TOKEN=123456:your-bot-token
SPOTIFY_CHAT_ID=your-numeric-chat-id
```

Then:

```powershell
python check.py --token     # 15 checks: config, inbox, token, offer page, QR codec
python bot.py               # start the bot
```

Then in Telegram:

```
/redeem https://www.spotify.com/in-en/ppt/swiggy3m/?code=XXXXXXXXXX
/redeem XXXXXXXXXX
/status  /qr  /creds  /cancel  /queue
```

Or drop a `.txt` with one link or code per line — every usable code is queued
and run one at a time.

## Files

| file | job |
|---|---|
| `bot.py` | Telegram front end, queue, worker thread, DM cadence |
| `worker.py` | the 8-stage job, one browser context each |
| `signup.py` | Spotify account creation against the recorded DOM |
| `tempmail.py` | mail.tm inbox: create, poll, read |
| `profile.py` | name / DOB / gender / 20-char password |
| `ui.py` | DOM helpers: click, fill, QR find, QR decode |
| `config.py` | every knob, one place |
| `check.py` | pre-flight verification |
| `recon.py` | DOM recorder for a single code, stops at the QR |
| `probe_checkout.py` | maps offer → purchase → UPI → QR, approves nothing |
| `probe_domains.py` | which temp-mail domains survive Spotify's signup filter |
| `test_checkout.py` | offline proof of address → UPI radio → pay → QR |
| `test_approval.py` | offline proof that approval is read from the account |
| `test_address.py` | offline proof of the State/County picker, both shapes |

## Facts established by running it

- **Vouchers are 10 chars, `[A-Za-z0-9]`, mixed case, digit optional.** Three of
  nine real codes contain no digit — a digit-requiring regex throws them away.
- **The code is validated server-side, after login.** A logged-in account that
  presents a dead code is bounced to `/premium/?ref=checkout` (or
  `checkout-error=true`). That bounce is the only reliable dead-link signal.
- **Headless Chromium is silently refused** by Spotify's invisible reCAPTCHA —
  the email step just never advances, no error shown. Headed scores fine, so
  headed is the default (`SPOTIFY_HEADLESS=1` to override).
- **React drops trailing characters** from `type()`; fields need the whole
  value inserted at once plus `input`/`change` dispatched by hand. That is what
  `signup._force` does.
- **The offer CTA is a `<button>`, not a link**, and a price-change notice sits
  over it on first visit and must be dismissed first.
- **The purchase sheet is a separate route**
  (`/in-en/purchase/offer/swiggy-in-ppt-3m-standard_individual-trial-3m/`),
  reached only from the offer page while signed in.
- **The checkout gates payment behind an Indian address.** With the code applied
  the page shows *Offer applied — ₹0.00 for 3 months* and an **Address** block;
  the whole *Payment method* and *Summary* sections stay greyed out until
  State/County is chosen and **Save Address** is pressed. A random state is
  enough — tax is computed from it and nothing else is mandatory.

## Signup stage

`signup.create()` drives the real four-step form (`#username` → `#new-password`
→ `#displayName`/`#year`/`select#month`/`#day`/gender → consent), and carries two
recovery paths that matter in practice:

- **Retry with backoff.** Spotify's invisible reCAPTCHA soft-blocks a busy IP for
  a minute or two and simply refuses to advance — no error, no alert. Each email
  attempt pauses 20s, then 35s, then gives up. This alone converts most
  "account was created but the session is not authenticated" failures into
  clean runs.
- **Login fallback.** If registration submits but no session sticks, the account
  usually exists anyway, so `signup.login()` signs in with the same credentials.
  Spotify's login defaults to an **email OTP**; the password form sits behind a
  *Log in with a password* link, which is what the code clicks. The accounts
  form submits through `button[data-testid=login-button]`, not the signup
  `data-testid=submit` — a detail that silently broke the first version.

Verified live: signup → `/account/overview/`, logout → login → back to
`/account/overview/`.

## Address stage

`worker.stage_address()` runs between the checkout and UPI:

1. detects the block by `State/County` / `Choose a state` / `Save Address`
2. picks a state at random from all 36 entries in `config.IN_STATES`
3. handles all three control shapes — native `<select>`, a `role=combobox`
   trigger with `<li role=option>` choices, and the plain clickable div
4. fills address/city/pincode only if the form happens to ask
5. presses **Save Address** and waits up to 45s for the payment pane

Verified offline against two mock checkouts in `test_address.py`:

```
[native] section=True picked=True saved=True payment_unlocked=True
[custom] section=True picked=True saved=True payment_unlocked=True
native=PASS  custom=PASS
```

## UPI stage

Payment methods are **radio rows**, not buttons — clicking the words
`UPI (QR code)` does nothing. `worker.select_upi()` walks three shapes:

1. a radio input whose surrounding label text mentions UPI (`check`/`click`,
   then `is_checked()` confirms it took)
2. a `<label>` carrying the row text
3. a `role=radio` row

Only after a radio is genuinely checked does **Summary** stop being greyed out
and the green **Complete purchase** button appear at the bottom of that card.
`worker.click_pay()` targets that label first, in this order:

```
complete purchase -> complete order -> pay now -> pay -> start subscription
-> subscribe -> buy now -> confirm payment -> continue -> confirm
```

`Confirm` / `Continue` sit last on purpose: the live page has confirm-style
controls elsewhere (cookie banners, plan editors) and pressing one costs a whole
step. Every candidate must also be visible *and* at least 8px tall, so a label
inside a collapsed card is never pressed.

After the press, `worker.adopt_popup()` checks whether Razorpay opened its own
tab and switches the job's page to it if so.

Verified offline against mock checkouts in `test_checkout.py`, which includes a
visible **Confirm** decoy that must remain untouched, and a real decodable QR:

```
[native] address_block=True state_picked=True address_saved=True
         payment_unlocked=True upi_radio=True summary_live=True
         pay_label_ok=True decoy_untouched=True qr_visible=True
         qr_captured=True qr_decoded=True
[custom] ... same, all True
native: PASS   custom: PASS
```

## Approval stage — the account is the truth, not the page

Razorpay's QR pane very often **never navigates** after a successful UPI
approval. The merchant callback lands, the subscription goes live, the browser
sits on the QR. Watching that page for "payment successful" means waiting for
something that is never going to arrive while the account is already Premium.

So `stage_approval` treats the page as a *fast path only* and asks the account
instead. Every `PREMIUM_POLL_SECONDS` (15s) a throwaway tab opens
`/account/subscription/` and `read_plan_state()` classifies it:

| verdict | meaning |
|---|---|
| `True` | subscription is live → `approved`, credentials sent |
| `False` | still on the free tier → keep waiting |
| `None` | unreadable or logged out → inconclusive, not a failure |

`read_plan_state` looks for real subscription vocabulary (`premium standard`,
`next payment`, `renews on`, `change plan`) against free-tier vocabulary
(`free plan`, `get premium`, `upgrade to premium`). Free markers are checked
first, so a page advertising the upgrade is never mistaken for a live plan.

The checkout page is never navigated away from — the probe uses its own tab, so
approval detection cannot break a payment in progress.

### `/check`

`/check` runs that same interrogation on demand.

- **live job** → checks its session; on `True` releases the credentials
- **nothing running** → signs back into the last stored account and looks, which
  is the only way to catch a mandate approved *after* the QR window closed

Verified offline in `test_approval.py`, including the exact stuck-QR case:

```
[plan] premium  -> True
[plan] free     -> False
[plan] login    -> None
[stuck] state=done by=account polls=3 creds_sent=True page_still_qr=True
[stuck] approved() on a live QR page -> False

plan_state: PASS
stuck_qr_recovers: PASS
qr_page_not_truth: PASS
```

## Credentials are written before payment, not after

The identity is appended to `accounts.jsonl` the moment `signup.create()`
returns — state `account_created`. A crash, a bot restart or a payment page that
never moves can no longer lose an account that exists. The final row is appended
again with the terminal state.

`/accounts` lists everything stored, newest last. Offline tests use codes
beginning `TEST`, which `persist()` refuses to write, so the ledger never fills
with mock rows.

## What it cannot do

It cannot mint codes. A code is a database row created for an account holding
Swiggy One; there is no derivation path and no anonymous oracle (a real code and
a random one render byte-identical pages). The tool redeems codes it is given —
it does not produce them.

## Warnings that matter

- Scanning the QR creates a **real UPI autopay mandate** on the account that
  scans it. A nominal amount is authorised and refunded, then ₹139/month starts
  after the 3-month trial unless cancelled. The final message carries the cancel
  link.
- `accounts.jsonl`, `codes.txt`, `spotify_state.json`, `shots/` and `recon/`
  contain live credentials and evidence — keep them out of any repo.
