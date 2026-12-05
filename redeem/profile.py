"""profile.py — throwaway identity for each Spotify signup."""

import random
import secrets
import string

FIRST = [
    "Arjun", "Rohan", "Kabir", "Aditya", "Neel", "Vikram", "Sameer", "Dhruv",
    "Ishaan", "Manav", "Reyansh", "Aarav", "Yash", "Nikhil", "Pranav", "Dev",
]

LAST = [
    "Sharma", "Mehta", "Kulkarni", "Nair", "Iyer", "Bose", "Reddy", "Chawla",
    "Bhatt", "Menon", "Sinha", "Kapoor", "Rao", "Gupta", "Joshi", "Varma",
]

MAIL_DOMAIN = "inbox.test"


def display_name() -> str:
    return f"{random.choice(FIRST)} {random.choice(LAST)}"


def birth_date() -> tuple[int, int, int]:
    """Return (year, month, day) — comfortably adult, valid every month."""
    year = random.randint(1995, 2001)
    month = random.randint(1, 12)
    day = random.randint(1, 28)          # keeps every month legal
    return year, month, day


def password(length: int = 20) -> str:
    """Mixed classes, no ambiguous glyphs, always satisfies Spotify's rules."""
    lower = string.ascii_lowercase.translate(str.maketrans("", "", "lo"))
    upper = string.ascii_uppercase.translate(str.maketrans("", "", "IO"))
    digits = "23456789"
    symbols = "!@#$%^&*"
    pools = [lower, upper, digits, symbols]
    core = [secrets.choice(p) for p in pools]
    core += [secrets.choice("".join(pools)) for _ in range(length - len(core))]
    secrets.SystemRandom().shuffle(core)
    return "".join(core)


def make(mail_domain: str = MAIL_DOMAIN) -> dict:
    name = display_name()
    local = "".join(ch.lower() for ch in name) + str(random.randint(10, 9999))
    local = "".join(ch for ch in local if ch.isalnum())
    year, month, day = birth_date()
    return {
        "name": name,
        "email": f"{local}@{mail_domain}",
        "password": password(),
        "year": year,
        "month": month,
        "day": day,
        "gender": random.choice(["Male", "Female"]),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(make(), indent=2))
