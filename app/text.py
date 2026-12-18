"""Small formatters shared by the collectors and the status summary."""

from __future__ import annotations

from datetime import datetime

_TITLES = {
    "geth": "Geth",
    "beacon": "Beacon",
    "validator": "Validator",
    "mevboost": "MEV-Boost",
}


def role_title(role: str) -> str:
    base, _, extra = role.partition("-")
    title = _TITLES.get(base, base[:1].upper() + base[1:])
    if extra:
        return f"{title} {extra}"
    return title


def short_error(exc: BaseException) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    line = text.splitlines()[0].strip()
    return line[:200]


def format_uptime(seconds: float) -> str:
    total = int(max(0, seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def format_bytes(n: int | float | None) -> str | None:
    if n is None:
        return None
    size = max(0.0, float(n))
    gib = 1024 ** 3
    mib = 1024 ** 2
    if size >= gib:
        return f"{size / gib:.1f} GB"
    return f"{size / mib:.0f} MB"


def parse_hex_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.startswith(("0x", "0X")):
            return int(text, 16)
        return int(text, 10)
    except ValueError:
        return None


def parse_docker_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.startswith("0001-01-01"):
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, rest = text.split(".", 1)
        digits: list[str] = []
        tz = ""
        for index, ch in enumerate(rest):
            if ch.isdigit():
                if len(digits) < 6:
                    digits.append(ch)
            else:
                tz = rest[index:]
                break
        text = head + "." + ("".join(digits) or "0") + tz
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None
