"""tempmail.py — mail.tm client: create an inbox, poll it, read a message.

REST only, stdlib only. Account is created on the fly; the password is derived
so the mailbox can be re-opened later for recovery mail.
"""

from __future__ import annotations

import json
import re
import secrets
import string
import time
import urllib.error
import urllib.request

API = "https://api.mail.tm"


def _req(path: str, method: str = "GET", body: dict | None = None,
         token: str | None = None, timeout: int = 25) -> dict | list | None:
    url = API + path
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        raise RuntimeError(f"mail.tm {method} {path} -> {e.code} {detail}") from e


class MailBox:
    def __init__(self, domain: str | None = None):
        self.address = ""
        self.password = ""
        self.token = ""
        self.id = ""
        self.domain = domain

    # ------------------------------------------------------------- lifecycle
    def create(self) -> "MailBox":
        domains = _req("/domains") or []
        if not domains:
            raise RuntimeError("mail.tm returned no domains")

        active = [d for d in domains if d.get("isActive") is not False] or domains

        if self.domain:
            pick = next((d for d in active if d["domain"] == self.domain), None)
        else:
            # Rotating the domain matters: Spotify's spam scoring tracks the
            # mailbox provider's domains, and mail.tm hands out several. Always
            # taking domains[0] meant every account came from the same one,
            # which is the first thing that gets flagged. A shuffled pick costs
            # nothing and spreads the risk.
            pick = secrets.choice(active)
        if not pick:
            raise RuntimeError(f"domain not offered: {self.domain}")

        self.domain = pick["domain"]
        allowed = pick.get("isActive") is not False

        alphabet = string.ascii_lowercase + string.digits
        for _ in range(4):
            local = "u" + "".join(secrets.choice(alphabet) for _ in range(11))
            self.address = f"{local}@{self.domain}"
            self.password = secrets.token_urlsafe(16)
            try:
                acc = _req("/accounts", "POST", {
                    "address": self.address,
                    "password": self.password,
                })
                self.id = (acc or {}).get("id", "")
                break
            except RuntimeError as e:
                if "422" in str(e) or "already" in str(e).lower():
                    continue
                raise
        else:
            raise RuntimeError("mail.tm would not allocate an address")

        tok = _req("/token", "POST", {
            "address": self.address,
            "password": self.password,
        }) or {}
        self.token = tok.get("token", "")
        if not self.token:
            raise RuntimeError("mail.tm issued no token")
        if not allowed:
            raise RuntimeError(f"domain inactive: {self.domain}")
        return self

    # ------------------------------------------------------------------ mail
    def messages(self) -> list[dict]:
        if not self.token:
            raise RuntimeError("mailbox not created")
        return _req("/messages?page=1", token=self.token) or []

    def message(self, mid: str) -> dict:
        return _req(f"/messages/{mid}", token=self.token) or {}

    def wait_for(self, predicate, timeout: int = 90, interval: float = 3.0):
        """Poll until predicate(message) is truthy; returns (message, full)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                for m in self.messages():
                    if predicate(m):
                        return m, self.message(m["id"])
            except Exception:
                pass
            time.sleep(interval)
        return None, None

    def wait_for_code(self, timeout: int = 90):
        def has_code(m):
            subject = (m.get("subject") or "").lower()
            intro = (m.get("intro") or "")
            return bool(re.search(r"\d{4,8}", intro)) or "code" in subject or "verify" in subject

        m, full = self.wait_for(has_code, timeout=timeout)
        if not m:
            return None, None
        blob = " ".join([
            full.get("subject") or "",
            full.get("text") or "",
            " ".join(full.get("html") or []) if isinstance(full.get("html"), list) else "",
        ])
        code = re.search(r"\b(\d{6})\b", blob) or re.search(r"\b(\d{4,8})\b", blob)
        return (code.group(1) if code else None), full


if __name__ == "__main__":
    mb = MailBox().create()
    print("address :", mb.address)
    print("password:", mb.password)
    print("inbox   :", len(mb.messages()), "message(s)")
