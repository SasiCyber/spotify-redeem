# ==================================================================
#  Swiggy -> Spotify bot  (auto pools + manual own-number mode)
# ==================================================================
BOT_TOKEN = "9227380113:AAES_E9AUizItrAzM_-x6G1IAdJFeVteKQ0"

HEADLESS = True
USE_PROXY = False
PROXY_USER = ""
PROXY_PASS = ""
PROXY_REGION = "in"

DB_URL = "https://suraj-tu-default-rtdb.firebaseio.com"
SMSS = "https://receive-smss.com"
OTP_TIMEOUT = 20
MAX_TRIES = 5
# ==================================================================

import os, sys, json, time, re, base64, random, tempfile, logging, asyncio, threading
from datetime import datetime
import urllib.request
import html as htmlmod

from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, CallbackContext
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.chrome.options import Options

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SHOT_DIR = os.path.join(BASE_DIR, "shots")
os.makedirs(SHOT_DIR, exist_ok=True)

PROXY_HOST, PROXY_PORT, LOCAL_PORT = "gw.dataimpulse.com", 823, 8899
REDEEM = "https://www.spotify.com/in-en/ppt/swiggy3m/?code="

PRIV_URLS = [
    "https://webviews.swiggy.com/swiggy-one-privileges/home/",
    "https://webviews.swiggy.com/swiggy-one-privileges/",
    "https://webviews.swiggy.com/swiggy-one-benefits/home/",
    "https://webviews.swiggy.com/swiggy-one-subscription/home/",
    "https://www.swiggy.com/swiggy-one/privileges",
]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36")

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s",
    handlers=[logging.FileHandler(os.path.join(BASE_DIR, "bot.log"), encoding="utf-8"),
              logging.StreamHandler(sys.stdout)])
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

USED_NUMBERS = set()
PHONE_SRC = {}
PICKS = {"n": 0}
BROWSERS = {}
STATE = {}
PHONE_RE = re.compile(r"(?:\+?91[-\s]?)?([6-9]\d{9})(?!\d)")


# ------------------------- proxy -------------------------
class LocalProxy:
    def __init__(self):
        self.auth = base64.b64encode(f"{PROXY_USER}:{PROXY_PASS}".encode()).decode()

    async def _pipe(self, r, w):
        try:
            while True:
                c = await r.read(65536)
                if not c:
                    break
                w.write(c)
                await w.drain()
        except Exception:
            pass
        finally:
            try:
                w.close()
            except Exception:
                pass

    async def _handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except Exception:
            writer.close()
            return
        p = head.split(b"\r\n", 1)[0].decode("latin-1").split()
        if len(p) < 2:
            writer.close()
            return
        method, target = p[0].upper(), p[1]
        try:
            ur, uw = await asyncio.open_connection(PROXY_HOST, PROXY_PORT)
        except Exception as e:
            logger.error("proxy connect: %s", e)
            writer.close()
            return
        if method == "CONNECT":
            uw.write((f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
                      f"Proxy-Authorization: Basic {self.auth}\r\n\r\n").encode())
            await uw.drain()
            try:
                resp = await ur.readuntil(b"\r\n\r\n")
            except Exception:
                writer.close()
                return
            writer.write(resp)
            await writer.drain()
            if b" 200" not in resp.split(b"\r\n", 1)[0]:
                logger.warning("proxy refused: %s", resp.split(b"\r\n", 1)[0].decode("latin-1"))
                uw.close()
                writer.close()
                return
        else:
            lines = head.split(b"\r\n")
            rest = [h for h in lines[1:] if h and not h.lower().startswith(b"proxy-authorization")]
            uw.write(b"\r\n".join([lines[0],
                f"Proxy-Authorization: Basic {self.auth}".encode()] + rest) + b"\r\n\r\n")
            await uw.drain()
        await asyncio.gather(self._pipe(reader, uw), self._pipe(ur, writer))

    async def _serve(self):
        srv = await asyncio.start_server(self._handle, "127.0.0.1", LOCAL_PORT)
        async with srv:
            await srv.serve_forever()

    def start(self):
        loop = asyncio.new_event_loop()

        def run():
            asyncio.set_event_loop(loop)
            loop.set_exception_handler(lambda l, c: None if isinstance(c.get("exception"), OSError)
                                       else l.default_exception_handler(c))
            loop.run_until_complete(self._serve())

        threading.Thread(target=run, daemon=True).start()


def check_proxy():
    try:
        o = urllib.request.build_opener(urllib.request.ProxyHandler(
            {"http": f"http://127.0.0.1:{LOCAL_PORT}", "https": f"http://127.0.0.1:{LOCAL_PORT}"}))
        logger.info("proxy OK, exit IP %s",
                    o.open("https://api.ipify.org", timeout=25).read().decode())
    except Exception as e:
        logger.error("PROXY CHECK FAILED: %s", e)


# ------------------------- helpers -------------------------
def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def to_lines(raw):
    txt = re.sub(r"<script.*?</script>", " ", raw, flags=re.S)
    txt = re.sub(r"<style.*?</style>", " ", txt, flags=re.S)
    txt = re.sub(r"<[^>]+>", "\n", txt)
    txt = htmlmod.unescape(txt)
    return [l.strip() for l in txt.split("\n") if l.strip()]


def parse_age(s):
    m = re.match(r"(\d+)\s*(second|minute|hour|day)", s.lower())
    if not m:
        return None
    return int(m.group(1)) * {"second": 1, "minute": 60, "hour": 3600, "day": 86400}[m.group(2)]


def otp_from(text):
    m = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    if m:
        return m.group(1)
    m = re.search(r"(?<!\d)(\d{4,8})(?!\d)", text)
    return m.group(1) if m else None


# ------------------------- firebase provider -------------------------
def db_json():
    return json.loads(http_get(DB_URL + "/.json") or "null")


def walk(node, path="", parent=None):
    yield path, node, parent
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk(v, f"{path}/{k}", node)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}/{i}", node)


def norm_phone(s):
    d = re.sub(r"\D", "", str(s or ""))
    if len(d) > 10:
        d = d[-10:]
    return d if len(d) == 10 and d[0] in "6789" else None


def scan(tree):
    phones, messages = set(), []
    for path, node, parent in walk(tree):
        if not isinstance(node, str):
            continue
        s = node.strip()
        if PHONE_RE.fullmatch(s) and len(s) <= 13:
            p = norm_phone(s)
            if p:
                phones.add(p)
        if len(node) > 12 and re.search(r"\d{4,8}", node):
            ctx = (json.dumps(parent) if parent is not None else "")[:2500]
            messages.append((path, node, ctx))
            for cand in PHONE_RE.findall(ctx + " " + path):
                q = norm_phone(cand)
                if q:
                    phones.add(q)
    return phones, messages


def fb_numbers():
    phones, messages = scan(db_json())
    score = {p: 0 for p in phones}
    for path, text, ctx in messages:
        for q in {norm_phone(c) for c in PHONE_RE.findall(ctx + " " + path)}:
            if q:
                score[q] = score.get(q, 0) + 1
                if "swiggy" in text.lower():
                    score[q] += 5
    return sorted(score, key=lambda k: (-score[k], random.random()))


def wait_fb(phone, baseline, timeout):
    seen = set(baseline)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(2)
        try:
            _, messages = scan(db_json())
        except Exception:
            continue
        for path, text, ctx in messages:
            if text in seen:
                continue
            if phone not in ctx and phone not in path:
                continue
            code = otp_from(text)
            if code:
                return code
    return None


# ------------------------- receive-smss provider -------------------------
def smss_numbers():
    raw = http_get(SMSS + "/")
    ids = re.findall(r"receive-smss\.com/sms/(\d+)/", raw)
    seen, out = set(), []
    for i in ids:
        if i in seen:
            continue
        seen.add(i)
        if len(i) == 12 and i.startswith("91"):
            out.append(i)
    return out


def smss_messages(d12):
    lines = to_lines(http_get(f"{SMSS}/sms/{d12}/"))
    out, i = [], 0
    while i < len(lines):
        if lines[i].lower() == "message":
            j, body = i + 1, []
            while j < len(lines) and lines[j].lower() != "sender":
                body.append(lines[j])
                j += 1
            k = j
            while k < len(lines) and lines[k].lower() != "time":
                k += 1
            age = None
            if k + 1 < len(lines):
                age = parse_age(lines[k + 1])
            if body:
                out.append((" ".join(body), age))
            i = k
        i += 1
    return out


def wait_smss(d12, baseline, timeout):
    seen = set(baseline)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(4)
        try:
            msgs = smss_messages(d12)
        except Exception:
            continue
        for text, age in msgs:
            if text in seen:
                continue
            if age is not None and age > 400:
                continue
            code = otp_from(text)
            if code:
                return code
    return None


# ------------------------- number picking -------------------------
def pick_number():
    PICKS["n"] += 1
    order = ["fb", "smss"] if PICKS["n"] % 2 else ["smss", "fb"]
    for src in order:
        if src == "fb":
            try:
                for p in fb_numbers():
                    if p in USED_NUMBERS:
                        continue
                    USED_NUMBERS.add(p)
                    PHONE_SRC[p] = ("fb", None)
                    return p
            except Exception as e:
                logger.warning("fb pool: %s", e)
        else:
            try:
                for d12 in smss_numbers():
                    p = d12[-10:]
                    if p in USED_NUMBERS:
                        continue
                    USED_NUMBERS.add(p)
                    PHONE_SRC[p] = ("smss", d12)
                    return p
            except Exception as e:
                logger.warning("smss pool: %s", e)
    USED_NUMBERS.clear()
    return None


def wait_for_otp(phone, baseline, timeout=OTP_TIMEOUT):
    src, d12 = PHONE_SRC.get(phone, ("fb", None))
    if src == "smss" and d12:
        return wait_smss(d12, baseline, timeout)
    return wait_fb(phone, baseline, timeout)


# ------------------------- browser -------------------------
def make_driver():
    o = Options()
    if USE_PROXY:
        o.add_argument(f"--proxy-server=http://127.0.0.1:{LOCAL_PORT}")
    if HEADLESS:
        o.add_argument("--headless=new")
    o.add_argument("--disable-gpu")
    o.add_argument("--window-size=430,932")
    o.add_argument("--disable-blink-features=AutomationControlled")
    o.add_argument(f"--user-agent={UA}")
    o.add_argument(f"--user-data-dir={tempfile.mkdtemp(prefix='sw_')}")
    o.add_argument("--no-first-run")
    o.add_argument("--lang=en-IN")
    o.add_experimental_option("excludeSwitches", ["enable-automation"])
    o.add_experimental_option("useAutomationExtension", False)
    d = webdriver.Chrome(options=o)
    d.set_page_load_timeout(60)
    d.execute_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
    return d


def go(d, url, wait=5):
    try:
        d.get(url)
    except Exception as e:
        logger.warning("load %s: %s", url, e)
    time.sleep(wait)


def shot(d, name):
    p = os.path.join(SHOT_DIR, f"{name}_{datetime.now():%H%M%S}.png")
    try:
        d.save_screenshot(p)
        return p
    except Exception:
        return None


def by_text(d, words, tags=("button", "a", "div", "span")):
    for w in words:
        for tag in tags:
            try:
                els = d.find_elements(By.XPATH,
                    f"//{tag}[contains(translate(normalize-space(.),"
                    f"'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'{w.lower()}')]")
                for el in els:
                    try:
                        if el.is_displayed() and el.size["height"] > 8:
                            return el
                    except Exception:
                        pass
            except Exception:
                pass
    return None


def visible_inputs(d):
    out = []
    for el in d.find_elements(By.CSS_SELECTOR, "input"):
        try:
            t = (el.get_attribute("type") or "text").lower()
            if el.is_displayed() and t not in ("hidden", "checkbox", "radio", "submit", "button"):
                out.append(el)
        except Exception:
            pass
    return out


def phone_input(d):
    ins = visible_inputs(d)
    for el in ins:
        ml = el.get_attribute("maxlength")
        ph = (el.get_attribute("placeholder") or "").lower()
        nm = ((el.get_attribute("name") or "") + (el.get_attribute("id") or "")).lower()
        if ml == "10" or "phone" in ph or "mobile" in ph or "mobile" in nm or "phone" in nm:
            return el
    for el in ins:
        if (el.get_attribute("type") or "text").lower() in ("tel", "text", "number"):
            return el
    return None


def otp_input(d, exclude=None):
    ins = visible_inputs(d)
    for el in ins:
        ml = el.get_attribute("maxlength")
        nm = ((el.get_attribute("name") or "") + (el.get_attribute("id") or "")
              + (el.get_attribute("autocomplete") or "")).lower()
        if ml in ("4", "5", "6") or "otp" in nm or "one-time-code" in nm:
            return el
    for el in reversed(ins):
        if exclude is not None and el == exclude:
            continue
        return el
    return None


def click_continue(d):
    el = by_text(d, ["continue", "verify", "login", "log in", "submit", "proceed"], tags=("button",))
    if el:
        try:
            el.click()
            return True
        except Exception:
            pass
    for s in ['button[type="submit"]', 'button[class*="continue"]']:
        try:
            d.find_element(By.CSS_SELECTOR, s).click()
            return True
        except Exception:
            pass
    return False


def dismiss_popups(d):
    for w in ("detect location", "detect my location", "use my location", "allow"):
        el = by_text(d, [w])
        if el:
            try:
                el.click()
                time.sleep(3)
                return
            except Exception:
                pass
    try:
        d.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
        time.sleep(1)
    except Exception:
        pass


def logged_in(d):
    low = d.page_source.lower()
    return "logout" in low or "my account" in low


def do_login(d, phone):
    for attempt in range(3):
        go(d, "https://www.swiggy.com", 8)
        low = d.page_source.lower()
        logger.info("title: %s", d.title)
        if "temporary glitch" in low or "we'll be back" in low:
            logger.warning("glitch page, retry %d", attempt + 1)
            time.sleep(10)
            continue
        break

    dismiss_popups(d)

    btn = by_text(d, ["sign in", "signin", "login", "log in"])
    if not btn:
        shot(d, "no_login_btn")
        try:
            logger.warning("page text: %s",
                           d.find_element(By.TAG_NAME, "body").text[:700].replace("\n", " | "))
        except Exception:
            pass
        return "nologinbtn"
    try:
        btn.click()
    except Exception:
        d.execute_script("arguments[0].click();", btn)
    time.sleep(4)

    el = phone_input(d)
    if not el:
        shot(d, "no_phone_field")
        return "nophone"
    el.clear()
    el.send_keys(phone)
    time.sleep(1)
    if not click_continue(d):
        try:
            el.send_keys(Keys.ENTER)
        except Exception:
            pass
    time.sleep(8)

    if not otp_input(d, exclude=el):
        shot(d, "no_otp_field")
        return "nootp"
    return "otp"


def fill_otp(d, code):
    el = otp_input(d)
    if not el:
        return False
    el.clear()
    el.send_keys(code)
    time.sleep(2)
    click_continue(d)
    time.sleep(9)
    return True


def looks_like_code(t):
    return (len(t) == 10 and any(c.isdigit() for c in t)
            and any(c.isupper() for c in t) and any(c.islower() for c in t))


def open_spotify_tile(d):
    for _ in range(2):
        tile = by_text(d, ["spotify"], tags=("div", "a", "button", "span"))
        if not tile:
            return False
        try:
            tile.click()
        except Exception:
            try:
                d.execute_script("arguments[0].click();", tile)
            except Exception:
                return False
        time.sleep(4)
        if by_text(d, ["get code", "generate", "reveal", "claim", "get coupon", "copy"],
                   tags=("button", "div", "span")):
            return True
    return True


def grab_code(d):
    notes = []
    for url in PRIV_URLS:
        go(d, url, 7)
        src = d.page_source
        notes.append(f"{url.rsplit('/', 2)[-2]}={'spotify' in src.lower()}")
        if "spotify" not in src.lower():
            continue
        open_spotify_tile(d)
        for label in ("get code", "generate", "reveal", "claim", "get coupon", "copy"):
            btn = by_text(d, [label], tags=("button", "div", "span"))
            if btn:
                try:
                    btn.click()
                    time.sleep(3)
                except Exception:
                    pass
        src = d.page_source
        for tok in re.findall(r"[A-Za-z0-9]{10}", src):
            if looks_like_code(tok):
                return tok, shot(d, "found"), url
    logger.info("probe: %s", " ".join(notes))
    return None, shot(d, "no_code"), None


def used_codes():
    p = os.path.join(BASE_DIR, "codes.txt")
    if not os.path.exists(p):
        return set()
    with open(p) as f:
        return {l.split("|")[0].strip() for l in f if l.strip()}


def mark_used(code, phone):
    with open(os.path.join(BASE_DIR, "codes.txt"), "a") as f:
        f.write(f"{code}|{phone}|{datetime.now():%Y-%m-%d %H:%M}\n")


# ------------------------- manual own-number flow -------------------------
def start_manual(phone):
    d = None
    try:
        d = make_driver()
        status = do_login(d, phone)
        return d, status
    except Exception as e:
        logger.error("manual start: %s", e)
        if d:
            try:
                d.quit()
            except Exception:
                pass
        return None, str(e)


def apply_otp(uid, code):
    d = BROWSERS.get(uid)
    if not d:
        return False
    if not fill_otp(d, code):
        return False
    return logged_in(d)


def finish_manual(uid, phone):
    d = BROWSERS.pop(uid, None)
    if not d:
        return {"phone": phone, "error": "browser lost"}
    try:
        if not logged_in(d):
            return {"phone": phone, "error": "login did not stick",
                    "shot": shot(d, "login_fail")}
        code, pic, url = grab_code(d)
        return {"phone": phone, "code": code, "shot": pic, "url": url}
    finally:
        try:
            d.quit()
        except Exception:
            pass


# ------------------------- auto run -------------------------
def attempt_number(phone):
    src, d12 = PHONE_SRC.get(phone, ("fb", None))
    baseline = []
    try:
        if src == "smss" and d12:
            baseline = [t for t, _ in smss_messages(d12)]
        else:
            _, base = scan(db_json())
            baseline = [t for _, t, _ in base]
    except Exception:
        pass

    d = None
    try:
        d = make_driver()
        status = do_login(d, phone)
        if status != "otp":
            return {"phone": phone, "error": status, "shot": shot(d, status), "retry": False}
        logger.info("waiting %ds for OTP [%s]...", OTP_TIMEOUT, src)
        otp = wait_for_otp(phone, baseline)
        if not otp:
            return {"phone": phone, "error": f"no OTP in {OTP_TIMEOUT}s [{src}]",
                    "shot": shot(d, "no_otp"), "retry": True}
        logger.info("got OTP %s", otp)
        if not fill_otp(d, otp):
            return {"phone": phone, "error": "OTP field disappeared",
                    "shot": shot(d, "otp_fail"), "retry": True}
        if not logged_in(d):
            return {"phone": phone, "error": "login did not stick",
                    "shot": shot(d, "login_fail"), "retry": True}
        logger.info("logged in")
        code, pic, url = grab_code(d)
        return {"phone": phone, "code": code, "shot": pic, "url": url, "retry": False}
    except Exception as e:
        logger.error("run error: %s", e)
        return {"phone": phone, "error": str(e),
                "shot": shot(d, "crash") if d else None, "retry": True}
    finally:
        if d:
            try:
                d.quit()
            except Exception:
                pass


def run_link(forced_phone=None):
    if forced_phone:
        return attempt_number(forced_phone)
    last, tries = None, 0
    while tries < MAX_TRIES:
        tries += 1
        phone = pick_number()
        if not phone:
            return {"error": "no numbers available"}
        logger.info("attempt %d/%d with %s", tries, MAX_TRIES, phone)
        last = attempt_number(phone)
        if last.get("code") or not last.get("retry"):
            return last
        logger.info("switching number")
    last["error"] = f"{last.get('error')} (after {tries} numbers)"
    return last


def run_batch(count):
    out = []
    for i in range(count):
        logger.info("link %d/%d", i + 1, count)
        out.append(run_link())
        if i < count - 1:
            time.sleep(random.uniform(6, 12))
    return out


# ------------------------- telegram -------------------------
async def start(update: Update, ctx: CallbackContext):
    await update.message.reply_text(
        "Two ways to use me:\n\n"
        "• /phone 9876543210 — your own number. I ask for the OTP and you type it here. "
        "Best if the account has Swiggy One.\n\n"
        "• Send 1-10 — I use temp numbers automatically (no One, so usually no code).\n\n"
        "/debug - check the number pools\n/cancel - drop the open browser")


async def cmd_debug(update: Update, ctx: CallbackContext):
    fb_n = fb_m = 0
    err = ""
    try:
        phones, messages = scan(await asyncio.to_thread(db_json))
        fb_n, fb_m = len(phones), len(messages)
    except Exception as e:
        err = f" fb-error={e}"
    try:
        sm = await asyncio.to_thread(smss_numbers)
    except Exception as e:
        sm, err = [], err + f" smss-error={e}"
    await update.message.reply_text(
        f"firebase numbers: {fb_n}\nfirebase messages: {fb_m}\n"
        f"smss india numbers: {len(sm)}{err}")


async def cmd_cancel(update: Update, ctx: CallbackContext):
    uid = update.effective_user.id
    STATE[uid] = None
    d = BROWSERS.pop(uid, None)
    if d:
        try:
            d.quit()
        except Exception:
            pass
    await update.message.reply_text("Cancelled.")


async def cmd_phone(update: Update, ctx: CallbackContext):
    parts = update.message.text.split()
    if len(parts) < 2:
        await update.message.reply_text("Usage: /phone 9876543210")
        return
    phone = norm_phone(parts[1])
    if not phone:
        await update.message.reply_text("Not a valid 10-digit number.")
        return

    uid = update.effective_user.id
    ctx.user_data["phone"] = phone
    PHONE_SRC[phone] = ("manual", None)
    await update.message.reply_text(f"Logging in {phone}...")

    d, status = await asyncio.to_thread(start_manual, phone)

    if status == "otp":
        BROWSERS[uid] = d
        STATE[uid] = "otp"
        await update.message.reply_text("OTP sent to your phone. Type the 6 digits here.")
    elif d and logged_in(d):
        BROWSERS[uid] = d
        await update.message.reply_text("Already logged in. Looking for the code...")
        r = await asyncio.to_thread(finish_manual, uid, phone)
        await report(update, r)
    else:
        if d:
            try:
                d.quit()
            except Exception:
                pass
        await update.message.reply_text(f"Stuck at: {status}")


async def report(update, r):
    if r.get("code"):
        code = r["code"]
        if code in used_codes():
            await update.message.reply_text(f"Code {code} already seen (number {r['phone']}).")
        else:
            mark_used(code, r["phone"])
            await update.message.reply_text(f"Code: {code}\n\n{REDEEM}{code}",
                                            disable_web_page_preview=True)
        return
    txt = f"Failed on {r.get('phone')}: {r.get('error')}"
    if r.get("shot"):
        try:
            await update.message.reply_photo(open(r["shot"], "rb"), caption=txt)
            return
        except Exception:
            pass
    await update.message.reply_text(txt)


async def on_text(update: Update, ctx: CallbackContext):
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    logger.info("%s: %s", uid, text)

    if STATE.get(uid) == "otp":
        digits = re.sub(r"\D", "", text)
        if len(digits) < 4:
            await update.message.reply_text("Send the 6-digit OTP from your SMS.")
            return
        STATE[uid] = None
        await update.message.reply_text("Submitting OTP...")
        ok = await asyncio.to_thread(apply_otp, uid, digits)
        if not ok:
            await update.message.reply_text("OTP did not take. Screenshot coming.")
        r = await asyncio.to_thread(finish_manual, uid, ctx.user_data.get("phone"))
        await report(update, r)
        return

    try:
        n = int(text)
        if not 1 <= n <= 10:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Send a number 1-10, or /phone <number>, or /debug")
        return

    status = await update.message.reply_text(f"Working on {n} link(s)...")
    results = await asyncio.to_thread(run_batch, n)
    for r in results:
        await report(update, r)
    try:
        await status.delete()
    except Exception:
        pass


def main():
    print("\n" + "=" * 45)
    if USE_PROXY:
        LocalProxy().start()
        time.sleep(1)
        check_proxy()
    else:
        print("No proxy - home IP.")
    print("=" * 45)
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(CommandHandler("phone", cmd_phone))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    print("\nRUNNING.\n")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")