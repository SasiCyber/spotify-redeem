"""test_address.py — offline proof that the checkout address stage works.

Renders a local page shaped like Spotify's Indian checkout (the layout in the
screenshot: State/County dropdown, Save Address, then a payment pane) and runs
the real Job.pick_state / click_save_address against it. Two variants:

    native     a plain <select> with the state list
    custom     a role=combobox button that opens a listbox of <li> options

    python test_address.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

import config
from worker import Job

STATES = "\n".join(f"<option value='{i}'>{s}</option>"
                   for i, s in enumerate(config.IN_STATES))

NATIVE = f"""<!doctype html><html><body>
<h1>Checkout</h1>
<div>Offer applied</div>
<h2>Address</h2>
<label>State/County</label>
<select name="state"><option value="">Choose a state</option>{STATES}</select>
<button onclick="unlock()">Save Address</button>
<div id="pm" style="display:none">
  <h2>Payment method</h2>
  <button>UPI</button><button>Card</button>
</div>
<script>
function unlock() {{
  const s = document.querySelector('select');
  if (!s.value) return;
  document.getElementById('pm').style.display = 'block';
}}
</script></body></html>"""

CUSTOM = f"""<!doctype html><html><body>
<h1>Checkout</h1>
<h2>Address</h2>
<label>State/County</label>
<div role="combobox" tabindex="0" onclick="openList()">Choose a state</div>
<ul id="list" role="listbox" style="display:none">
{''.join(f'<li role="option" onclick="pick(this)">{s}</li>' for s in config.IN_STATES)}
</ul>
<button onclick="unlock()">Save Address</button>
<div id="pm" style="display:none"><h2>Payment method</h2><button>UPI</button></div>
<script>
let chosen = '';
function openList() {{
  const l = document.getElementById('list');
  l.style.display = l.style.display === 'none' ? 'block' : 'none';
}}
function pick(el) {{ chosen = el.innerText; document.querySelector('[role=combobox]').innerText = chosen;
  document.getElementById('list').style.display = 'none'; }}
function unlock() {{ if (chosen) document.getElementById('pm').style.display = 'block'; }}
</script></body></html>"""


def run_case(name: str, html: str) -> bool:
    path = Path(tempfile.gettempdir()) / f"checkout_{name}.html"
    path.write_text(html, encoding="utf-8")

    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        ctx = b.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.goto(path.as_uri())
        page.wait_for_timeout(500)

        job = Job("TESTTEST00", notify=lambda t, p=None: None)
        job.page = page
        job.ctx = ctx

        present = job.address_section_present()
        state = "Maharashtra"
        picked = job.pick_state(state)
        saved = job.click_save_address()
        page.wait_for_timeout(600)
        unlocked = job.payment_methods_visible()

        print(f"  [{name}] section={present} picked={picked} "
              f"saved={saved} payment_unlocked={unlocked}")
        if name == "native":
            val = page.locator("select").first.input_value()
            print(f"  [{name}] select value index={val}")
        else:
            label = page.locator("[role=combobox]").first.inner_text()
            print(f"  [{name}] combobox label={label!r}")

        b.close()
        return all((present, picked, saved, unlocked))


def main():
    ok_native = run_case("native", NATIVE)
    ok_custom = run_case("custom", CUSTOM)
    print(f"\nnative={'PASS' if ok_native else 'FAIL'}  "
          f"custom={'PASS' if ok_custom else 'FAIL'}")
    return 0 if (ok_native and ok_custom) else 1


if __name__ == "__main__":
    sys.exit(main())
