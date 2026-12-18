"""Public IP, optional hostname check, and a short TCP reachability check.

A failed IP lookup is not treated as "internet down". Reachability is the
TCP connect time to 1.1.1.1, 8.8.8.8, and Quad9 at 9.9.9.9.

The last different public address is kept in memory and in WAN_STATE_PATH.
The first address recorded is a baseline, not a change. A stale fallback
does not record a new observation. A successful lookup is reused for one
minute so the page does not call the IP services on every refresh. The TCP
checks still run each time. DDNS_HOSTNAME, when set, is resolved at most
once a minute and compared as IPv4. This does not update any DNS name and
it does not store dynamic-DNS credentials.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.config import Settings, get_settings
from app.health import OK, UNKNOWN, WARN, internet_level
from app.text import short_error

_PROVIDERS = (
    ("ipify", "https://api.ipify.org"),
    ("ifconfig.me", "https://ifconfig.me/ip"),
    ("icanhazip", "https://icanhazip.com"),
)
_PROBES = (
    ("Cloudflare", "1.1.1.1", 443),
    ("Google", "8.8.8.8", 443),
    ("Quad9", "9.9.9.9", 443),
)
_HEADERS = {"User-Agent": "ValidatorWatch/0.1", "Accept": "text/plain"}
_WAN: dict = {"ip": None, "source": None, "at": 0.0}
_WAN_OK_SECONDS = 60.0
_HISTORY: dict = {}
_HISTORY_PATH: str | None = None
_STATE_ERROR: str | None = None
_LOCK = threading.Lock()
_DDNS_TTL = 60.0
_DDNS: dict = {
    "hostname": "",
    "at": 0.0,
    "addresses": [],
    "error": None,
    "checked_at": None,
    "resolved": False,
}
_DDNS_LOCK: asyncio.Lock | None = None
_HISTORY_KEYS = ("current", "previous", "changed_at", "stable_since", "change_count")


def parse_public_ip(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    raw = raw.splitlines()[0].strip().strip('"').strip("'")
    if raw.startswith("{") and raw.endswith("}"):
        try:
            raw = str(json.loads(raw).get("ip") or "").strip()
        except json.JSONDecodeError:
            return None
    if " " in raw:
        raw = raw.split()[0]
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if not getattr(ip, "is_global", False):
        return None
    return str(ip)


def _blank_history() -> dict:
    return {
        "current": None,
        "previous": None,
        "changed_at": None,
        "stable_since": None,
        "change_count": 0,
    }


def _is_global_v4(value: str) -> bool:
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    return addr.version == 4 and bool(getattr(addr, "is_global", False))


def apply_observation(history: dict, ip: str, now: datetime) -> bool:
    """Record ip. The first address is a baseline. Return True when the record changed."""
    stamp = now.astimezone(timezone.utc).isoformat()
    if not history.get("current"):
        history["current"] = ip
        history["previous"] = None
        history["changed_at"] = None
        history["stable_since"] = stamp
        history["change_count"] = 0
        return True
    if history["current"] == ip:
        return False
    history["previous"] = history["current"]
    history["current"] = ip
    history["changed_at"] = stamp
    history["stable_since"] = stamp
    history["change_count"] = int(history.get("change_count") or 0) + 1
    return True


def load_history(path: str) -> dict:
    history = _blank_history()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return history
    if not isinstance(raw, dict):
        return history
    current = raw.get("current")
    if isinstance(current, str) and current:
        history["current"] = current
    previous = raw.get("previous")
    if isinstance(previous, str) and previous:
        history["previous"] = previous
    for key in ("changed_at", "stable_since"):
        value = raw.get(key)
        if isinstance(value, str) and value:
            history[key] = value
    count = raw.get("change_count")
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        history["change_count"] = count
    return history


def save_history(path: str, history: dict) -> str | None:
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        payload = {key: history.get(key) for key in _HISTORY_KEYS}
        temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
    except OSError as exc:
        return short_error(exc)
    return None


def _public_fields(history: dict, state_error: str | None) -> dict:
    fields = {
        "previous": history.get("previous"),
        "changed_at": history.get("changed_at"),
        "stable_since": history.get("stable_since"),
        "change_count": int(history.get("change_count") or 0),
    }
    if state_error:
        fields["state_error"] = state_error
    return fields


def _history_for(path: str) -> dict:
    global _HISTORY_PATH
    if _HISTORY_PATH != path:
        _HISTORY.clear()
        _HISTORY.update(load_history(path))
        _HISTORY_PATH = path
    return _HISTORY


def observe_public_ip(ip: str, path: str, now: datetime | None = None) -> dict:
    global _STATE_ERROR
    moment = now or datetime.now(timezone.utc)
    with _LOCK:
        history = _history_for(path)
        changed = apply_observation(history, ip, moment)
        if changed or _STATE_ERROR:
            _STATE_ERROR = save_history(path, history)
        return _public_fields(history, _STATE_ERROR)


def history_fields(path: str) -> dict:
    with _LOCK:
        return _public_fields(_history_for(path), _STATE_ERROR)


def ddns_verdict(
    hostname: str,
    addresses: list[str] | None,
    current_ip: str | None,
    error: str | None,
    checked_at: str | None,
    fresh_ip: bool,
) -> dict:
    name = (hostname or "").strip()
    if not name:
        return {"configured": False, "level": UNKNOWN}
    public: list[str] = []
    saw_private = False
    for item in addresses or []:
        if _is_global_v4(item):
            if item not in public:
                public.append(item)
        elif item:
            saw_private = True
    verdict = {
        "configured": True,
        "hostname": name,
        "addresses": public,
        "matches": None,
        "level": UNKNOWN,
        "error": error,
        "checked_at": checked_at,
    }
    if error:
        return verdict
    if not public:
        verdict["error"] = "hostname resolved to a private address" if saw_private else "no IPv4 address"
        return verdict
    if not fresh_ip or not current_ip or not _is_global_v4(current_ip):
        return verdict
    verdict["matches"] = current_ip in public
    verdict["level"] = OK if verdict["matches"] else WARN
    verdict["error"] = None
    return verdict


def resolve_ipv4(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, 443, socket.AF_INET, socket.SOCK_STREAM)
    found: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in found:
            found.append(ip)
    return found


def _ddns_lock() -> asyncio.Lock:
    global _DDNS_LOCK
    if _DDNS_LOCK is None:
        _DDNS_LOCK = asyncio.Lock()
    return _DDNS_LOCK


def reset_wan_cache() -> None:
    global _HISTORY_PATH, _STATE_ERROR, _DDNS_LOCK
    _DDNS_LOCK = None
    with _LOCK:
        _WAN["ip"] = None
        _WAN["source"] = None
        _WAN["at"] = 0.0
        _HISTORY.clear()
        _HISTORY_PATH = None
        _STATE_ERROR = None
        _DDNS.update({
            "hostname": "",
            "at": 0.0,
            "addresses": [],
            "error": None,
            "checked_at": None,
            "resolved": False,
        })


async def collect_network(settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    timeout = httpx.Timeout(settings.http_timeout)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, headers=_HEADERS) as client:
            wan, checks = await asyncio.gather(_wan(client, settings), _probes(settings.http_timeout))
    except Exception as exc:  # noqa: BLE001
        wan = _wan_fallback(short_error(exc), settings.wan_state_path)
        checks = [
            {"name": name, "host": host, "port": port, "ok": False, "latency_ms": None, "error": "check failed"}
            for name, host, port in _PROBES
        ]
    fresh = bool(wan.get("ip")) and not wan.get("stale")
    ddns = await _ddns(settings.ddns_hostname, wan.get("ip"), fresh)
    level = internet_level(checks)
    online = any(item.get("ok") for item in checks)
    return {
        "wan": wan,
        "internet": {"level": level, "online": online, "checks": checks},
        "ddns": ddns,
    }


def _wan_fallback(error: str, path: str) -> dict:
    fields = history_fields(path)
    if _WAN["ip"] and (time.time() - float(_WAN["at"])) < 600:
        return {"ip": _WAN["ip"], "source": _WAN["source"], "stale": True, "error": error, **fields}
    return {"ip": None, "source": None, "stale": False, "error": error, **fields}


async def _wan(client: httpx.AsyncClient, settings: Settings) -> dict:
    cached_at = float(_WAN["at"] or 0)
    if _WAN["ip"] and (time.time() - cached_at) < _WAN_OK_SECONDS:
        fields = history_fields(settings.wan_state_path)
        return {"ip": _WAN["ip"], "source": _WAN["source"], "stale": False, "error": None, **fields}
    errors: list[str] = []
    for name, url in _PROVIDERS:
        try:
            response = await client.get(url)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {short_error(exc)}")
            continue
        if response.status_code != 200:
            errors.append(f"{name}: HTTP {response.status_code}")
            continue
        ip = parse_public_ip(response.text[:200])
        if not ip:
            errors.append(f"{name}: no public IP in the reply")
            continue
        _WAN["ip"] = ip
        _WAN["source"] = name
        _WAN["at"] = time.time()
        fields = observe_public_ip(ip, settings.wan_state_path)
        return {"ip": ip, "source": name, "stale": False, "error": None, **fields}
    return _wan_fallback(errors[0] if errors else "public IP lookup failed", settings.wan_state_path)


async def _ddns(hostname: str, current_ip: str | None, fresh_ip: bool) -> dict:
    name = (hostname or "").strip()
    if not name:
        return {"configured": False, "level": UNKNOWN}
    async with _ddns_lock():
        now_mono = time.monotonic()
        cached = (
            _DDNS["resolved"]
            and _DDNS["hostname"] == name
            and (now_mono - float(_DDNS["at"])) < _DDNS_TTL
        )
        if cached:
            addresses = list(_DDNS["addresses"])
            error = _DDNS["error"]
            checked_at = _DDNS["checked_at"]
        else:
            checked_at = datetime.now(timezone.utc).isoformat()
            try:
                addresses = await asyncio.to_thread(resolve_ipv4, name)
                error = None
            except Exception as exc:  # noqa: BLE001
                addresses = []
                error = short_error(exc)
            _DDNS.update({
                "hostname": name,
                "at": time.monotonic(),
                "addresses": addresses,
                "error": error,
                "checked_at": checked_at,
                "resolved": True,
            })
        return ddns_verdict(name, addresses, current_ip, error, checked_at, fresh_ip)


async def _probes(timeout: float) -> list[dict]:
    return list(await asyncio.gather(*[_tcp(name, host, port, timeout) for name, host, port in _PROBES]))


async def _tcp(name: str, host: str, port: int, timeout: float) -> dict:
    started = time.perf_counter()
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        return {"name": name, "host": host, "port": port, "ok": True, "latency_ms": elapsed, "error": None}
    except Exception as exc:  # noqa: BLE001
        return {
            "name": name,
            "host": host,
            "port": port,
            "ok": False,
            "latency_ms": None,
            "error": short_error(exc),
        }
