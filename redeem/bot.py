"""bot.py — Telegram front end for the Spotify trial redemptor.

Commands
    /redeem <url|code>      queue one offer
    /batch                  queue several at once (send them space/comma separated)
    /status                 current job + queue depth
    /qr                     resend the last QR + decoded upi:// intent
    /check                  ask Spotify whether the account is Premium now
    /creds                  resend the last successful credentials
    /cancel                 kill the running browser, drop the queue
    /queue                  list queued codes

Send a .txt file (one URL or code per line) and every usable code is queued.

Run:
    python bot.py
"""

from __future__ import annotations

import json
import queue
import re
import sys
import threading
import time
import traceback
from datetime import datetime
from io import BytesIO
from pathlib import Path

import telebot
from telebot import types

import config
from worker import Job, verify_account, probe_code

# --------------------------------------------------------------------------- boot
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BOT = telebot.TeleBot(config.BOT_TOKEN, parse_mode=None)
LOCK = threading.Lock()
JOB_QUEUE: "queue.Queue[tuple[str, int]]" = queue.Queue()
STATE = {
    "running": False,
    "current": None,          # {"code":..., "chat":..., "state":...}
    "last_qr": None,          # {"code":..., "path":..., "payload":...}
    "last_creds": None,       # {"code":..., "email":..., "pass":..., "state":...}
    "cancel": threading.Event(),
    "since": None,
    "job": None,              # the live Job, so /check can interrogate it
}

CODE_FULL = re.compile(r"[A-Za-z0-9]{10}")


# --------------------------------------------------------------------------- helpers
def log(msg: str):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def extract_codes(raw: str) -> list[str]:
    """Pull voucher codes out of any mix of links, bare codes and chatter."""
    out, seen = [], set()
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        url_match = re.search(r"code=([A-Za-z0-9]{10})", line)
        token = url_match.group(1) if url_match else None
        if not token:
            m = re.fullmatch(r"\s*([A-Za-z0-9]{10})\s*", line)
            if m:
                token = m.group(1)
        if not token:
            for m in CODE_FULL.finditer(line):
                token = m.group(0)
                break
        if token and token not in seen:
            seen.add(token)
            out.append(token)
    return out


def seen_codes() -> set[str]:
    """Codes that genuinely finished — no free retries blocked, no lost accounts.

    Only a `done` that was confirmed *by the account* is truly finished. An
    earlier version skipped anything marked `done`, which meant a run that
    released credentials on a bad reading could never be retried with the same
    code. Anything short of that stays eligible: retrying costs a browser
    session, and a code can come alive again if the earlier block was transient.
    """
    done = set()
    if config.ACCOUNTS.exists():
        try:
            for line in config.ACCOUNTS.read_text(encoding="utf-8",
                                                  errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not row.get("code"):
                    continue
                if row.get("state") == "done" and row.get("confirmed_by") == "account":
                    done.add(row["code"])
        except Exception:
            pass
    return done


def authorized(message) -> bool:
    return message.chat.id == config.CHAT_ID


def reply(chat: int, text: str, photo: str | None = None, markdown: bool = False):
    """Send text and/or a photo, swallowing transport errors so the job survives."""
    kw = {"parse_mode": "Markdown"} if markdown else {}
    try:
        if photo and Path(photo).exists():
            with open(photo, "rb") as fh:
                BOT.send_photo(chat, fh, caption=text[:1000], **kw)
            return
    except Exception as e:
        log(f"photo send failed: {e}")
    try:
        BOT.send_message(chat, text[:4000], **kw)
    except Exception as e:
        log(f"message send failed: {e}")


def enqueue(code: str, chat: int):
    JOB_QUEUE.put((code, chat))
    log(f"queued {code} -> queue depth {JOB_QUEUE.qsize()}")


# --------------------------------------------------------------------------- notify bridge
def make_notify(chat: int):
    """Worker calls notify(text, photo); QR payloads get captured for /qr."""

    def notify(text: str, photo: str | None = None):
        reply(chat, text, photo)

        if text.startswith("[6/8]"):
            payload = None
            m = re.search(r"`(upi://[^`]+)`", text)
            if m:
                payload = m.group(1)
            with LOCK:
                STATE["last_qr"] = {
                    "code": (STATE["current"] or {}).get("code"),
                    "path": photo,
                    "payload": payload,
                }

        if text.startswith("[8/8]"):
            email = re.search(r"email:\s*(\S+)", text)
            pw = re.search(r"pass\s*:\s*(\S+)", text)
            with LOCK:
                STATE["last_creds"] = {
                    "code": (STATE["current"] or {}).get("code"),
                    "email": email.group(1) if email else None,
                    "pass": pw.group(1) if pw else None,
                    "at": datetime.now().strftime("%H:%M:%S"),
                }

        with LOCK:
            if STATE["current"]:
                sm = re.match(r"\[(\d/8)\]", text)
                if sm:
                    STATE["current"]["state"] = sm.group(1)

    return notify


# --------------------------------------------------------------------------- worker loop
def worker_loop():
    while True:
        code, chat = JOB_QUEUE.get()
        with LOCK:
            STATE["running"] = True
            STATE["current"] = {"code": code, "chat": chat, "state": "0/8"}
            STATE["cancel"].clear()
            STATE["since"] = time.time()

        log(f"start {code}")
        try:
            job = Job(code, notify=make_notify(chat), headed=not config.HEADLESS)
            job.stop = STATE["cancel"]
            with LOCK:
                STATE["job"] = job
            result = job.run()
            log(f"{code} -> {result.get('state')}")
            if result.get("state") not in ("done", "approved"):
                reply(chat, f"{code}: stopped at {result.get('state')} "
                            f"{result.get('error', '')}".strip())
        except Exception as e:
            log(f"job crashed: {e}\n{traceback.format_exc()}")
            reply(chat, f"{code}: crash — {str(e)[:300]}")
        finally:
            with LOCK:
                STATE["running"] = False
                STATE["current"] = None
                STATE["job"] = None
            JOB_QUEUE.task_done()
            time.sleep(6)


threading.Thread(target=worker_loop, daemon=True, name="worker").start()


# --------------------------------------------------------------------------- commands
@BOT.message_handler(commands=["start", "help"])
def cmd_start(message):
    if not authorized(message):
        return
    reply(message.chat.id,
          "spotify trial redemptor\n\n"
          "/redeem <url|code>  queue one offer\n"
          "/batch <urls...>    queue several\n"
          "/status             running job + queue\n"
          "/queue              list waiting codes\n"
          "/qr                 resend last QR\n"
          "/check              ask Spotify if the account is Premium now\n"
          "/creds              resend last credentials\n"
          "/accounts           every stored account, newest last\n"
          "/retry <code>       queue a code again, ignoring the ledger\n"
          "/probe <code>       test a code with a stored account, no signup\n"
          "/cancel             kill running job and clear queue\n\n"
          "Or send a .txt with one link/code per line.")


@BOT.message_handler(commands=["redeem"])
def cmd_redeem(message):
    if not authorized(message):
        return
    raw = message.text.split(maxsplit=1)
    if len(raw) < 2:
        reply(message.chat.id, "usage: /redeem <offer url or 10-char code>")
        return
    codes = extract_codes(raw[1])
    if not codes:
        reply(message.chat.id, "no 10-character code found in that text")
        return
    done = seen_codes()
    fresh = [c for c in codes if c not in done]
    skipped = [c for c in codes if c in done]
    for c in fresh:
        enqueue(c, message.chat.id)
    msg = f"queued {len(fresh)}: {', '.join(fresh)}" if fresh else "nothing new to queue"
    if skipped:
        msg += f"\nalready done: {', '.join(skipped)}"
    reply(message.chat.id, msg)


@BOT.message_handler(commands=["batch"])
def cmd_batch(message):
    if not authorized(message):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        reply(message.chat.id, "usage: /batch <code1> <code2> <url3> ...")
        return
    codes = extract_codes(parts[1].replace(",", "\n").replace(";", "\n"))
    done = seen_codes()
    fresh = [c for c in codes if c not in done]
    for c in fresh:
        enqueue(c, message.chat.id)
    reply(message.chat.id,
          f"queued {len(fresh)}: {', '.join(fresh)}" if fresh else "nothing new")


@BOT.message_handler(commands=["status"])
def cmd_status(message):
    if not authorized(message):
        return
    with LOCK:
        running = STATE["running"]
        cur = dict(STATE["current"] or {})
        since = STATE["since"]
    depth = JOB_QUEUE.qsize()
    if running and cur:
        elapsed = int(time.time() - since) if since else 0
        reply(message.chat.id,
              f"running : {cur['code']} at stage {cur.get('state')}\n"
              f"elapsed : {elapsed}s\n"
              f"queued  : {depth}")
    else:
        reply(message.chat.id, f"idle\nqueued  : {depth}")


@BOT.message_handler(commands=["queue"])
def cmd_queue(message):
    if not authorized(message):
        return
    with JOB_QUEUE.mutex:
        items = list(JOB_QUEUE.queue)
    if not items:
        reply(message.chat.id, "queue empty")
        return
    lines = [f"{i + 1}. {code}" for i, (code, _) in enumerate(items[:40])]
    reply(message.chat.id, "waiting:\n" + "\n".join(lines))


def last_account() -> dict | None:
    """The most recent row that carries usable credentials."""
    if not config.ACCOUNTS.exists():
        return None
    try:
        rows = config.ACCOUNTS.read_text(encoding="utf-8",
                                         errors="replace").splitlines()
    except Exception:
        return None
    for line in reversed(rows):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if row.get("email") and row.get("password"):
            return row
    return None


@BOT.message_handler(commands=["check"])
def cmd_check(message):
    """Ask Spotify whether the account is Premium, right now.

    Necessary because Razorpay's QR pane frequently never changes after a
    successful approval — the subscription goes live and the browser sits on
    the QR. This reaches past the page and reads the account.

    With a live job it interrogates that job's session. With nothing running it
    signs back into the last account and looks, which is the only way to catch a
    mandate approved after the QR window already closed.
    """
    if not authorized(message):
        return

    with LOCK:
        job = STATE["job"]

    if job is not None:
        reply(message.chat.id, f"checking {job.code}'s account…")
        try:
            verdict = job.force_check()
        except Exception as e:
            reply(message.chat.id, f"check failed: {str(e)[:200]}")
            return

        if verdict is True:
            reply(message.chat.id, "the account IS Premium — releasing credentials")
            try:
                job.release()
            except Exception as e:
                reply(message.chat.id, f"release failed: {str(e)[:200]}")
        elif verdict is False:
            reply(message.chat.id,
                  "account is still on the free plan.\n\n"
                  "If the bank said approved, Spotify's callback can lag — "
                  "send /check again in 30s. If it stays free, cancel the "
                  "autopay mandate in your UPI app so nothing is charged later.")
        else:
            reply(message.chat.id,
                  "could not read the subscription page — the session may have "
                  "dropped. Send /creds to see if it already went through.")
        return

    row = last_account()
    if not row:
        reply(message.chat.id, "no live job and no stored account to check")
        return

    reply(message.chat.id,
          f"no live job — signing back into {row['email']} to check")

    def run():
        try:
            out = verify_account(row["email"], row["password"],
                                 headed=not config.HEADLESS)
        except Exception as e:
            reply(message.chat.id, f"check crashed: {str(e)[:200]}")
            return

        if out.get("premium") is True:
            reply(message.chat.id,
                  "the account IS Premium — here are the credentials\n\n"
                  f"email: {row['email']}\n"
                  f"pass : {row['password']}\n"
                  f"code : {row.get('code')}\n"
                  f"cancel: {config.CANCEL_URL}",
                  out.get("shot"))
            with LOCK:
                STATE["last_creds"] = {
                    "code": row.get("code"),
                    "email": row["email"],
                    "pass": row["password"],
                    "at": datetime.now().strftime("%H:%M:%S"),
                }
        elif out.get("premium") is False:
            reply(message.chat.id,
                  "signed in fine, but the account is still on the free plan.\n\n"
                  "That means the mandate never reached Spotify. Cancel it in "
                  "your UPI app under Autopay so nothing is charged, then run "
                  "/redeem again with a fresh code.",
                  out.get("shot"))
        elif out.get("signed_in"):
            reply(message.chat.id,
                  "signed in but the subscription page was inconclusive — "
                  "shot attached, look at it yourself.",
                  out.get("shot"))
        else:
            reply(message.chat.id,
                  "could not sign in to that account — Spotify may be rate "
                  "limiting this IP. Try /check again in a minute.")

    threading.Thread(target=run, daemon=True).start()


@BOT.message_handler(commands=["qr"])
def cmd_qr(message):
    if not authorized(message):
        return
    with LOCK:
        qr = dict(STATE["last_qr"] or {})
    if not qr:
        reply(message.chat.id, "no QR captured yet this session")
        return
    caption = f"QR for {qr.get('code')}"
    if qr.get("payload"):
        caption += f"\n{qr['payload']}"
    reply(message.chat.id, caption, qr.get("path"))


@BOT.message_handler(commands=["creds"])
def cmd_creds(message):
    if not authorized(message):
        return
    with LOCK:
        cr = dict(STATE["last_creds"] or {})
    if not cr:
        reply(message.chat.id, "no credentials captured yet this session")
        return
    reply(message.chat.id,
          f"code : {cr.get('code')}\n"
          f"email: {cr.get('email')}\n"
          f"pass : {cr.get('pass')}\n"
          f"at   : {cr.get('at')}")


@BOT.message_handler(commands=["accounts"])
def cmd_accounts(message):
    """Everything the ledger holds, newest last, so creds are never invisible."""
    if not authorized(message):
        return
    if not config.ACCOUNTS.exists():
        reply(message.chat.id, "ledger is empty")
        return
    try:
        rows = [json.loads(l) for l in
                config.ACCOUNTS.read_text(encoding="utf-8",
                                          errors="replace").splitlines() if l.strip()]
    except Exception as e:
        reply(message.chat.id, f"could not read ledger: {e}")
        return

    # one line per code, newest state wins
    latest = {}
    for r in rows:
        if r.get("email"):
            latest[r.get("code")] = r
    if not latest:
        reply(message.chat.id, "ledger has no accounts yet")
        return

    lines = []
    for code, r in list(latest.items())[-15:]:
        lines.append(f"{code} [{r.get('state')}]\n"
                     f"  {r.get('email')}\n"
                     f"  {r.get('password')}")
    reply(message.chat.id, "accounts (newest 15):\n\n" + "\n".join(lines))


@BOT.message_handler(commands=["retry"])
def cmd_retry(message):
    """Queue a code again even if the ledger says it was already handled."""
    if not authorized(message):
        return
    raw = message.text.split(maxsplit=1)
    if len(raw) < 2:
        reply(message.chat.id, "usage: /retry <code or link>")
        return
    codes = extract_codes(raw[1])
    if not codes:
        reply(message.chat.id, "no 10-character code in that")
        return
    for c in codes:
        enqueue(c, message.chat.id)
    reply(message.chat.id, f"re-queued {', '.join(codes)}")


@BOT.message_handler(commands=["probe"])
def cmd_probe(message):
    """Test a code against an account we already own — no new signup burned."""
    if not authorized(message):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        reply(message.chat.id, "usage: /probe <code or link>")
        return
    codes = extract_codes(parts[1])
    if not codes:
        reply(message.chat.id, "no 10-character code in that")
        return
    code = codes[0]
    row = last_account()
    if not row:
        reply(message.chat.id, "no stored account to reuse — send a code with "
                               "/redeem instead")
        return

    reply(message.chat.id, f"probing {code} with {row['email']} — no new "
                           f"account will be created")

    def run():
        try:
            out = probe_code(code, row["email"], row["password"],
                             headed=not config.HEADLESS)
        except Exception as e:
            reply(message.chat.id, f"probe crashed: {str(e)[:200]}")
            return

        if not out.get("signed_in"):
            reply(message.chat.id,
                  "could not sign in to the stored account — Spotify may be "
                  "rate limiting. Try again in a minute.")
        elif out.get("accepted"):
            reply(message.chat.id,
                  f"{code}: ACCEPTED — the purchase sheet opened.\n"
                  f"Run /retry {code} to finish it properly.", out.get("shot"))
        else:
            reply(message.chat.id,
                  f"{code}: not usable.\n\nreason: {out.get('reason')}\n"
                  f"landed: {out.get('reached', '')[:80]}", out.get("shot"))

    threading.Thread(target=run, daemon=True).start()


@BOT.message_handler(commands=["cancel"])
def cmd_cancel(message):
    if not authorized(message):
        return
    STATE["cancel"].set()
    with JOB_QUEUE.mutex:
        JOB_QUEUE.queue.clear()
    reply(message.chat.id, "cancel signal sent, queue cleared")


# --------------------------------------------------------------------------- txt upload
@BOT.message_handler(content_types=["document"])
def on_document(message):
    if not authorized(message):
        return
    doc = message.document
    if not (doc.file_name or "").lower().endswith((".txt", ".csv", ".md")):
        reply(message.chat.id, "send a .txt with one url or code per line")
        return
    try:
        info = BOT.get_file(doc.file_id)
        blob = BOT.download_file(info.file_path)
        text = blob.decode("utf-8", "replace")
    except Exception as e:
        reply(message.chat.id, f"could not read the file: {e}")
        return

    codes = extract_codes(text)
    if not codes:
        reply(message.chat.id, "no codes found in that file")
        return

    done = seen_codes()
    fresh = [c for c in codes if c not in done]
    dupes = [c for c in codes if c in done]
    for c in fresh:
        enqueue(c, message.chat.id)
    reply(message.chat.id,
          f"file {doc.file_name}: {len(codes)} codes, "
          f"{len(fresh)} queued, {len(dupes)} already done"
          + (f"\nqueued: {', '.join(fresh)}" if fresh else ""))


@BOT.message_handler(content_types=["text"])
def on_text(message):
    if not authorized(message):
        return
    codes = extract_codes(message.text)
    if codes:
        done = seen_codes()
        fresh = [c for c in codes if c not in done]
        for c in fresh:
            enqueue(c, message.chat.id)
        reply(message.chat.id,
              f"queued {', '.join(fresh)}" if fresh else "already done")
    else:
        reply(message.chat.id, "not a code or link — /help for commands")


# --------------------------------------------------------------------------- run
def main():
    log(f"polling as bot, allowlisted chat {config.CHAT_ID}")
    log(f"headless={'on' if config.HEADLESS else 'off'}  "
        f"qr_wait={config.QR_WAIT_SECONDS}s")
    while True:
        try:
            BOT.infinity_polling(timeout=30, long_polling_timeout=25,
                                 none_stop=True, skip_pending=True)
        except Exception as e:
            log(f"polling dropped: {e} — restarting in 5s")
            time.sleep(5)


if __name__ == "__main__":
    main()
