"""test_checkout.py — offline proof for the address, UPI, pay and QR stages.

Two mock checkouts shaped like the real Indian one (the screenshot flow):

    native   State/County as a plain <select>
    custom   State/County as a role=combobox with <li role=option> choices

Both carry, in order: address block -> payment radio rows -> dead Summary ->
a visible **Confirm** decoy -> **Complete purchase** -> a real QR canvas.

The decoy exists because the live page has Confirm-style controls lying around
(cookie banners, plan editors) and pressing them costs a whole step. The test
fails if click_pay ever returns the decoy.

    python test_checkout.py
"""

from __future__ import annotations

import base64
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

import config

QR_PAYLOAD = "upi://pay?pa=spotify@axisbank&pn=Spotify&am=2.00&cu=INR"


def qr_data_uri() -> tuple[str, bool]:
    """A genuinely decodable QR as a data URI, so the capture path is honest."""
    try:
        import cv2
    except Exception:
        return "", False

    detector = cv2.QRCodeDetector()
    encoder = cv2.QRCodeEncoder.create()
    img = encoder.encode(QR_PAYLOAD)
    img = cv2.resize(img, (300, 300), interpolation=cv2.INTER_NEAREST)
    img = cv2.copyMakeBorder(img, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        return "", False

    # prove the payload survives an encode/decode round trip before using it
    probe, _, _ = detector.detectAndDecode(cv2.imdecode(buf, cv2.IMREAD_COLOR))
    good = (probe or "").strip() == QR_PAYLOAD
    return "data:image/png;base64," + base64.b64encode(buf.tobytes()).decode(), good


STATES = "\n".join(f"<option value='{i}'>{s}</option>"
                   for i, s in enumerate(config.IN_STATES))


def radio_block(qr_src: str) -> str:
    qr_el = (f'<img id="qr" alt="QR code" src="{qr_src}" width="300" height="300" '
             f'style="display:none">' if qr_src else
             '<canvas id="qr" width="300" height="300" style="display:none"></canvas>')
    return f"""
<div id="methods">
  <label class="row"><input type="radio" name="pm" value="upi" onchange="pick()">
    <span>UPI (QR code)</span></label>
  <label class="row"><input type="radio" name="pm" value="card" onchange="pick()">
    <span>Credit or debit card</span></label>
</div>
<div id="summary" style="opacity:.35">Summary</div>
<button id="decoy" onclick="window.__decoy=(window.__decoy||0)+1">Confirm</button>
<button id="pay" style="display:none" onclick="showQr()">Complete purchase</button>
{qr_el}
<script>
function pick() {{ document.getElementById('summary').style.opacity = 1;
  document.getElementById('pay').style.display = 'inline-block'; }}
function showQr() {{ document.getElementById('qr').style.display = 'block'; }}
</script>
"""


SHELL = """<!doctype html><html><body>
<h1>Checkout</h1>
<div>Offer applied</div>
<h2>Address</h2>
<label>State/County</label>
{state_control}
<button onclick="unlock()">Save Address</button>
<div id="payment" style="display:none">
  <h2>Payment method</h2>
  {rows}
</div>
<script>
function unlock() {{ {unlock_body} }}
</script>
</body></html>"""


def page_html(mode: str, qr_src: str) -> str:
    if mode == "native":
        control = (f"<select name='state'><option value=''>Choose a state</option>"
                   f"{STATES}</select>")
        unlock = ("const s=document.querySelector('select');"
                  "if(!s.value) return;"
                  "document.getElementById('payment').style.display='block';")
    else:
        control = ('<div role="combobox" tabindex="0" onclick="ol()">Choose a state</div>'
                   '<ul id="l" role="listbox" style="display:none">'
                   + "".join(f'<li role="option" onclick="pk(this)">{s}</li>'
                             for s in config.IN_STATES)
                   + "</ul>")
        unlock = ("if(!window.__s) return;"
                  "document.getElementById('payment').style.display='block';")

    extra = ""
    if mode == "custom":
        extra = ("<script>window.__s='';function ol(){const l=document"
                 ".getElementById('l');l.style.display=l.style.display==='none'?"
                 "'block':'none';}function pk(e){window.__s=e.innerText;"
                 "document.querySelector('[role=combobox]').innerText=window.__s;"
                 "document.getElementById('l').style.display='none';}</script>")

    return SHELL.format(state_control=control, rows=radio_block(qr_src),
                        unlock_body=unlock) + extra


def run_case(mode: str, qr_src: str) -> dict:
    path = Path(tempfile.gettempdir()) / f"checkout_{mode}.html"
    path.write_text(page_html(mode, qr_src), encoding="utf-8")

    from worker import Job

    checks = {}
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        ctx = b.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.goto(path.as_uri())
        page.wait_for_timeout(400)

        job = Job("TESTTEST00", notify=lambda t, p=None: None)
        job.page = page
        job.ctx = ctx

        checks["address_block"] = job.address_section_present()
        checks["state_picked"] = job.pick_state("Karnataka")
        checks["address_saved"] = job.click_save_address()
        page.wait_for_timeout(500)
        checks["payment_unlocked"] = job.payment_methods_visible()

        checks["upi_radio"] = job.select_upi() if checks["payment_unlocked"] else False
        page.wait_for_timeout(400)
        checks["summary_live"] = (
            page.evaluate("() => getComputedStyle(document.getElementById("
                          "'summary')).opacity") == "1")

        label = job.click_pay() if checks["upi_radio"] else None
        page.wait_for_timeout(500)
        checks["pay_label_ok"] = bool(label) and "complete purchase" in label.lower()
        checks["decoy_untouched"] = page.evaluate("() => !window.__decoy")
        checks["qr_visible"] = page.evaluate(
            "() => { const q = document.getElementById('qr');"
            " return !!q && getComputedStyle(q).display !== 'none'; }")

        captured = job.capture_qr() if checks["qr_visible"] else None
        checks["qr_captured"] = bool(captured)

        import ui
        payload = ui.decode_qr(captured) if captured else None
        checks["qr_decoded"] = payload == QR_PAYLOAD

        print(f"  [{mode}] " + " ".join(f"{k}={v}" for k, v in checks.items()))
        print(f"  [{mode}] pay={label!r} payload={(payload or '')[:46]}")

        b.close()
    return checks


def main():
    qr_src, roundtrip_ok = qr_data_uri()
    if not roundtrip_ok:
        print("QR encoder unavailable — cannot prove the capture path")
        return 1

    results = {}
    for mode in ("native", "custom"):
        results[mode] = run_case(mode, qr_src)

    print()
    failed = []
    for mode, checks in results.items():
        bad = [k for k, v in checks.items() if not v]
        print(f"{mode}: {'PASS' if not bad else 'FAIL ' + ', '.join(bad)}")
        failed.extend(bad)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
