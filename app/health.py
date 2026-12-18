"""Color rules for the status page.

Unknown means "we could not measure it". It stays on that card and does
not turn a healthy host red. A known fault (container exited, disk full,
beacon out of sync, internet down) does.
"""

from __future__ import annotations

from datetime import datetime, timezone

OK = "ok"
WARN = "warn"
CRIT = "crit"
UNKNOWN = "unknown"

# A public-IP change stays on the banner for about 10 minutes.
WAN_CHANGE_ALERT_SECONDS = 600

_TITLES = {
    OK: "Healthy",
    WARN: "Warning",
    CRIT: "Down",
    UNKNOWN: "Unknown",
}


def disk_level(used_pct: float | None) -> str:
    if used_pct is None:
        return UNKNOWN
    if used_pct >= 95:
        return CRIT
    if used_pct >= 85:
        return WARN
    return OK


def cpu_level(pct: float | None) -> str:
    if pct is None:
        return UNKNOWN
    if pct >= 95:
        return CRIT
    if pct >= 85:
        return WARN
    return OK


def mem_level(pct: float | None) -> str:
    if pct is None:
        return UNKNOWN
    if pct >= 95:
        return CRIT
    if pct >= 85:
        return WARN
    return OK


def load_level(m1: float | None, cpu_count: int | None) -> str:
    if m1 is None or not cpu_count:
        return UNKNOWN
    ratio = m1 / cpu_count
    if ratio >= 6:
        return CRIT
    if ratio >= 2.5:
        return WARN
    return OK


def container_level(status: str, restart_count: int | None = None, health: str | None = None) -> str:
    state = (status or "").lower()
    if state == "running":
        if health == "unhealthy":
            return WARN
        if restart_count is not None and restart_count >= 5:
            return WARN
        return OK
    if state in {"restarting", "created", "paused"}:
        return WARN
    if state in {"missing", "exited", "dead", "removing"}:
        return CRIT
    return UNKNOWN


def internet_level(checks: list[dict]) -> str:
    if not checks:
        return UNKNOWN
    ok = [item for item in checks if item.get("ok")]
    if not ok:
        return CRIT
    if len(ok) < len(checks):
        return WARN
    best = min(float(item.get("latency_ms") or 0) for item in ok)
    if best >= 500:
        return WARN
    return OK


def geth_level(reachable: bool, syncing: bool | None) -> str:
    if not reachable or syncing is None:
        return UNKNOWN
    if syncing:
        return WARN
    return OK


def beacon_level(
    *,
    reachable: bool,
    is_syncing: bool | None,
    sync_distance: int | None,
    el_offline: bool | None,
    is_optimistic: bool | None,
) -> str:
    if not reachable:
        return UNKNOWN
    if el_offline:
        return CRIT
    if sync_distance is not None and sync_distance > 16:
        return CRIT
    if is_syncing or is_optimistic:
        return WARN
    if sync_distance is None:
        return UNKNOWN
    if sync_distance > 2:
        return WARN
    return OK


def beacon_synced(
    *,
    reachable: bool,
    is_syncing: bool | None,
    sync_distance: int | None,
    el_offline: bool | None,
) -> bool | None:
    if not reachable:
        return None
    if el_offline or is_syncing:
        return False
    if sync_distance is None:
        return None
    return sync_distance <= 2


def mev_level(configured: bool, reachable: bool, status_code: int | None) -> str:
    if not configured or not reachable:
        return UNKNOWN
    if status_code in {200, 204}:
        return OK
    return WARN


def wan_change_is_recent(changed_at: str | None, now: datetime | None = None) -> bool:
    if not changed_at:
        return False
    try:
        stamp = datetime.fromisoformat(changed_at)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    age = (current - stamp).total_seconds()
    return 0 <= age <= WAN_CHANGE_ALERT_SECONDS


def banner_level(levels: list[str]) -> str:
    concrete = [level for level in levels if level in {OK, WARN, CRIT}]
    if CRIT in concrete:
        return CRIT
    if WARN in concrete:
        return WARN
    if concrete:
        return OK
    return UNKNOWN


def build_summary(host: dict, containers: dict, network: dict, chain: dict) -> dict:
    levels: list[str] = []
    alerts: list[str] = []
    notes: list[str] = []

    for key in ("cpu", "memory", "load"):
        item = host.get(key) or {}
        levels.append(item.get("level") or UNKNOWN)

    for disk in host.get("disks") or []:
        if disk.get("scope") != "host":
            continue
        levels.append(disk.get("level") or UNKNOWN)
        used = disk.get("used_pct")
        if isinstance(used, (int, float)) and used >= 85:
            label = disk.get("label") or "Disk"
            alerts.append(f"{label} is {used:.0f}% full")

    if host.get("error"):
        notes.append(str(host["error"]))

    for card in containers.get("containers") or []:
        levels.append(card.get("level") or UNKNOWN)
        if card.get("level") == CRIT:
            title = card.get("title") or card.get("name") or "Container"
            label = card.get("status_label") or card.get("status") or "down"
            alerts.append(f"{title} is {label}")

    if not containers.get("available", False) and containers.get("error"):
        notes.append(str(containers["error"]))

    internet = network.get("internet") or {}
    net_level = internet.get("level") or UNKNOWN
    levels.append(net_level)
    if net_level == CRIT:
        alerts.append("Internet unreachable")

    wan = network.get("wan") or {}
    previous = wan.get("previous")
    current_ip = wan.get("ip")
    if previous and current_ip and previous != current_ip:
        change = f"Public IP changed from {previous} to {current_ip}"
        notes.append(change)
        if wan_change_is_recent(wan.get("changed_at")):
            alerts.append(change)
            levels.append(WARN)
    if wan.get("state_error"):
        notes.append(f"WAN history was not saved: {wan['state_error']}")

    ddns = network.get("ddns") or {}
    if ddns.get("configured") and ddns.get("level") == WARN:
        hostname = ddns.get("hostname") or "DDNS hostname"
        alerts.append(f"Public IP does not match {hostname}")
        levels.append(WARN)
    elif ddns.get("configured") and ddns.get("level") == UNKNOWN and ddns.get("error"):
        hostname = ddns.get("hostname") or "DDNS hostname"
        notes.append(f"{hostname}: {ddns['error']}")

    geth = (chain or {}).get("geth") or {}
    beacon = (chain or {}).get("beacon") or {}
    mev = (chain or {}).get("mev") or {}
    for part in (geth, beacon, mev):
        levels.append(part.get("level") or UNKNOWN)
    if geth.get("syncing") is True:
        alerts.append("Execution client is still syncing")
    if beacon.get("reachable") and beacon.get("synced") is False:
        alerts.append("Beacon is not synced")

    forward_ports: list[int] = []
    for part in (geth, beacon):
        if not part.get("inbound_warn"):
            continue
        for port in part.get("p2p_ports") or []:
            if port not in forward_ports:
                forward_ports.append(port)
    if forward_ports:
        shown = " / ".join(str(port) for port in forward_ports)
        alerts.append(f"No inbound peers – check port forwarding on {shown}")
        levels.append(WARN)

    level = banner_level(levels)
    if alerts:
        headline = alerts[0] if len(alerts) == 1 else f"{alerts[0]} (+{len(alerts) - 1})"
    elif level == OK:
        headline = "Host, containers, and internet are in range."
    elif notes:
        headline = notes[0]
    elif level == UNKNOWN:
        headline = "Not enough data yet."
    else:
        headline = "Check the cards below."

    return {
        "level": level,
        "title": _TITLES[level],
        "headline": headline,
        "alerts": alerts,
        "notes": notes,
    }
