"""Host CPU, memory, disk, load, and network counters.

psutil reads /proc. HOST_PROC (or /host/proc when the host root is mounted)
is pointed at the validator machine so a container does not report its own
tiny writable layer as the chain disk.
"""

from __future__ import annotations

import os
import socket
import threading
import time

import psutil

from app.config import Settings, get_settings, host_proc, host_root, iter_home_dirs
from app.health import UNKNOWN, cpu_level, disk_level, load_level, mem_level
from app.text import format_bytes, format_uptime, short_error

_LOCK = threading.Lock()
_NET = {"at": None, "rx": 0, "tx": 0}

_CHAIN_RELS = (
    "blockchain",
    "var/lib/go-pulse",
    "var/lib/geth",
)
_MOUNT_TOKENS = ("blockchain", "chaindata", "geth")
_MOUNT_SKIP = ("/proc", "/sys", "/dev", "/run", "docker", "overlay", "kubelet")


def collect_host(settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    with _LOCK:
        previous = psutil.PROCFS_PATH
        psutil.PROCFS_PATH = host_proc()
        try:
            return _collect(settings)
        except Exception as exc:  # noqa: BLE001 — the page must keep rendering
            return _empty(short_error(exc))
        finally:
            psutil.PROCFS_PATH = previous


def _empty(error: str | None) -> dict:
    unknown = {"percent": None, "level": UNKNOWN}
    return {
        "error": error,
        "hostname": socket.gethostname(),
        "lan": [],
        "uptime_seconds": None,
        "uptime_label": "—",
        "cpu": dict(unknown),
        "memory": {"percent": None, "used_label": None, "total_label": None, "level": UNKNOWN},
        "load": {"m1": None, "m5": None, "m15": None, "cpu_count": None, "level": UNKNOWN},
        "disks": [],
        "network": {"rx_bps": None, "tx_bps": None},
    }


def _collect(settings: Settings) -> dict:
    body = _empty(None)
    body["hostname"] = _hostname()
    body["lan"] = _lan()
    try:
        booted = psutil.boot_time()
        uptime = max(0.0, time.time() - booted)
        body["uptime_seconds"] = int(uptime)
        body["uptime_label"] = format_uptime(uptime)
    except Exception as exc:  # noqa: BLE001
        body["error"] = short_error(exc)

    try:
        pct = round(float(psutil.cpu_percent(interval=0.2)), 1)
        body["cpu"] = {"percent": pct, "level": cpu_level(pct)}
    except Exception as exc:  # noqa: BLE001
        body["cpu"] = {"percent": None, "level": UNKNOWN, "error": short_error(exc)}

    try:
        vm = psutil.virtual_memory()
        used = max(0, vm.total - vm.available)
        pct = round((used / vm.total) * 100, 1) if vm.total else None
        body["memory"] = {
            "percent": pct,
            "used": used,
            "total": vm.total,
            "used_label": format_bytes(used),
            "total_label": format_bytes(vm.total),
            "level": mem_level(pct),
        }
    except Exception as exc:  # noqa: BLE001
        body["memory"] = {
            "percent": None,
            "used_label": None,
            "total_label": None,
            "level": UNKNOWN,
            "error": short_error(exc),
        }

    cpus = _cpu_count(psutil.PROCFS_PATH)
    body["load"] = _load(psutil.PROCFS_PATH, cpus)
    body["disks"] = _disks(settings)
    body["network"] = _net_rates()
    return body


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _hostname() -> str:
    root = host_root()
    if root:
        path = "/etc/hostname" if root == "/" else os.path.join(root, "etc/hostname")
        text = _read_text(path)
        if text and text.strip():
            return text.strip()
    return socket.gethostname()


def _lan() -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    try:
        pairs = psutil.net_if_addrs().items()
    except Exception:  # noqa: BLE001
        return found
    for name, addrs in pairs:
        if name == "lo":
            continue
        for addr in addrs:
            if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                found.append({"iface": name, "address": addr.address})
    return found


def _cpu_count(proc: str) -> int:
    text = _read_text(os.path.join(proc, "cpuinfo"))
    if text:
        count = sum(1 for line in text.splitlines() if line.startswith("processor"))
        if count:
            return count
    return psutil.cpu_count(logical=True) or 1


def _load(proc: str, cpu_count: int) -> dict:
    m1 = m5 = m15 = None
    text = _read_text(os.path.join(proc, "loadavg"))
    parsed = False
    if text:
        parts = text.split()
        try:
            m1, m5, m15 = float(parts[0]), float(parts[1]), float(parts[2])
            parsed = True
        except (ValueError, IndexError):
            parsed = False
    if not parsed:
        try:
            m1, m5, m15 = os.getloadavg()
        except OSError:
            pass
    return {
        "m1": None if m1 is None else round(m1, 2),
        "m5": None if m5 is None else round(m5, 2),
        "m15": None if m15 is None else round(m15, 2),
        "cpu_count": cpu_count,
        "level": load_level(m1, cpu_count),
    }


def _net_rates() -> dict:
    try:
        counters = psutil.net_io_counters(pernic=True)
    except Exception:  # noqa: BLE001
        return {"rx_bps": None, "tx_bps": None}
    rx = tx = 0
    for name, row in counters.items():
        if name == "lo":
            continue
        rx += int(row.bytes_recv)
        tx += int(row.bytes_sent)
    now = time.monotonic()
    rx_bps = tx_bps = None
    if _NET["at"] is not None:
        dt = now - float(_NET["at"])
        prev_rx = int(_NET["rx"])
        prev_tx = int(_NET["tx"])
        if dt > 0 and rx >= prev_rx and tx >= prev_tx:
            rx_bps = round((rx - prev_rx) / dt, 1)
            tx_bps = round((tx - prev_tx) / dt, 1)
    _NET["at"] = now
    _NET["rx"] = rx
    _NET["tx"] = tx
    return {"rx_bps": rx_bps, "tx_bps": tx_bps}


def _disks(settings: Settings) -> list[dict]:
    root = host_root()
    disks: list[dict] = []
    if root:
        root_path = root
        disks.append(_disk("root", root_path, "host"))
        chain = _chain_dir(settings, root)
        if chain and not _same_device(root_path, chain):
            disks.append(_disk("blockchain", chain, "host"))
        elif chain:
            disks[0]["label"] = "blockchain"
            disks[0]["path"] = chain
            disks[0]["note"] = "same filesystem as the host root"
    else:
        card = _disk("container", "/", "container")
        card["note"] = "Host root is not mounted. This is the container filesystem, not the chain disk."
        card["level"] = UNKNOWN
        disks.append(card)
    return [card for card in disks if card.get("path")]


def _disk(label: str, path: str, scope: str) -> dict:
    try:
        usage = psutil.disk_usage(path)
    except OSError as exc:
        return {
            "label": label,
            "path": path,
            "scope": scope,
            "free_gb": None,
            "total_gb": None,
            "used_pct": None,
            "free_pct": None,
            "level": UNKNOWN,
            "error": short_error(exc),
        }
    used_pct = round(float(usage.percent), 1)
    free_pct = round(max(0.0, 100.0 - used_pct), 1)
    return {
        "label": label,
        "path": path,
        "scope": scope,
        "free_gb": round(usage.free / (1024 ** 3), 1),
        "total_gb": round(usage.total / (1024 ** 3), 1),
        "free_label": format_bytes(usage.free),
        "total_label": format_bytes(usage.total),
        "used_pct": used_pct,
        "free_pct": free_pct,
        "level": disk_level(used_pct),
    }


def _same_device(left: str, right: str) -> bool:
    try:
        return os.stat(left).st_dev == os.stat(right).st_dev
    except OSError:
        return False


def _chain_dir(settings: Settings, root: str) -> str | None:
    explicit = settings.data_dir.strip()
    if explicit and os.path.isdir(explicit):
        return explicit
    found: list[str] = []
    for rel in _CHAIN_RELS:
        path = os.path.join(root, rel) if root != "/" else "/" + rel
        if os.path.isdir(path):
            found.append(path)
    for home in iter_home_dirs(root):
        path = os.path.join(home, "blockchain")
        if path not in found and os.path.isdir(path):
            found.append(path)
    mounts = os.path.join(psutil.PROCFS_PATH, "mounts")
    text = _read_text(mounts)
    lines = text.splitlines() if text else []
    for line in lines:
        parts = line.split()
        if len(parts) < 2:
            continue
        mountpoint = parts[1].replace("\\040", " ")
        low = mountpoint.lower()
        if any(skip in low for skip in _MOUNT_SKIP):
            continue
        if not any(token in low for token in _MOUNT_TOKENS):
            continue
        visible = mountpoint if os.path.isdir(mountpoint) else ""
        if not visible and root:
            joined = mountpoint if root == "/" else os.path.join(root, mountpoint.lstrip("/"))
            if os.path.isdir(joined):
                visible = joined
        if visible:
            found.append(visible)
    if not found:
        return None
    found.sort(key=lambda path: (0 if "blockchain" in path else 1, len(path)))
    return found[0]
