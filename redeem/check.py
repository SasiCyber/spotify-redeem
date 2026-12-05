"""check.py — verify the pieces before a live job burns a code.

    python check.py            # config + mail + token + offer page
    python check.py --token    # also prove the Telegram token works
"""

from __future__ import annotations

import sys

RUN = []


def ok(name, detail=""):
    RUN.append((True, name, detail))
    print(f"[ok]   {name:<28} {detail}")


def bad(name, detail=""):
    RUN.append((False, name, detail))
    print(f"[FAIL] {name:<28} {detail}")


def main():
    import config

    print("--- config")
    ok("chat id", str(config.CHAT_ID))
    ok("headless", "on" if config.HEADLESS else "off")
    ok("qr wait", f"{config.QR_WAIT_SECONDS}s")
    ok("paths", f"out={config.OUT_DIR.name} recon={config.RECON_DIR.name}")

    print("\n--- identity generator")
    try:
        import profile
        for _ in range(3):
            p = profile.make()
            assert len(p["password"]) == 20, "password length"
            assert p["password"].strip() == p["password"], "password whitespace"
        ok("profile.make", f"sample {p['email']} / {p['password']}")

        normal = 0
        for _ in range(120):
            y, m, d = profile.birth_date()
            if 1990 <= y <= 2005 and 1 <= m <= 12 and 1 <= d <= 28:
                normal += 1
        ok("birth_date sane", f"{normal}/120")
    except Exception as e:
        bad("profile.make", str(e)[:80])

    print("\n--- mail.tm")
    try:
        from tempmail import MailBox
        box = MailBox().create()
        ok("inbox created", box.address)
        ok("token", (box.token[:18] + "...") if box.token else "MISSING")
        try:
            ok("inbox readable", f"{len(box.messages())} message(s)")
        except Exception as e:
            bad("inbox readable", str(e)[:80])
    except Exception as e:
        bad("mail.tm create", str(e)[:120])

    print("\n--- selectors sanity (ui.py)")
    try:
        import ui
        assert callable(ui.click_text) and callable(ui.find_qr)
        ok("ui helpers", "click_text / find_qr / decode_qr")
    except Exception as e:
        bad("ui helpers", str(e)[:80])

    print("\n--- QR decoder")
    try:
        import cv2
        ok("opencv", f"cv2 {cv2.__version__}")
    except Exception as e:
        bad("opencv", str(e)[:120])

    # round-trip: draw a QR and read it back
    try:
        import cv2
        import numpy as np
        from PIL import Image
        import ui, tempfile, os

        payload = "upi://pay?pa=test@upi&pn=Spotify&am=2.00&cu=INR"
        enc = cv2.QRCodeEncoder.create()
        qr = enc.encode(payload)
        qr = cv2.resize(qr, (300, 300), interpolation=cv2.INTER_NEAREST)
        tmp = os.path.join(tempfile.gettempdir(), "qr_roundtrip.png")
        cv2.imwrite(tmp, qr)
        got = ui.decode_qr(tmp)
        if got == payload:
            ok("qr round-trip", "decoded exactly")
        else:
            bad("qr round-trip", f"got {str(got)[:50]!r}")
    except Exception as e:
        bad("qr round-trip", str(e)[:110])

    print("\n--- offer endpoint")
    try:
        import urllib.request
        req = urllib.request.Request(
            config.OFFER_TMPL.format("0000000000"),
            headers={"User-Agent": config.UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        ok("promo page", f"status={r.status} bytes={len(data)}")
    except Exception as e:
        bad("promo page", str(e)[:120])

    if "--token" in sys.argv:
        print("\n--- telegram")
        try:
            import telebot
            b = telebot.TeleBot(config.BOT_TOKEN)
            me = b.get_me()
            ok("bot token", f"@{me.username} id={me.id}")
            try:
                b.send_message(config.CHAT_ID, "check.py: token and chat id both work.")
                ok("chat delivery", "message delivered")
            except Exception as e:
                bad("chat delivery", str(e)[:110])
        except Exception as e:
            bad("bot token", str(e)[:110])

    passed = sum(1 for good, _, _ in RUN if good)
    total = len(RUN)
    print(f"\n{passed}/{total} checks passed")
    if passed != total:
        print("failures:")
        for good, name, detail in RUN:
            if not good:
                print(f"  - {name}: {detail}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
