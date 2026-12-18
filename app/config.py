"""Environment configuration.

Invalid numbers fall back to the documented defaults so a typo in .env
cannot crash the process on the next refresh. BIND_ADDRESS is checked
once at startup.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass

_OFF = {"", "off", "none", "disabled", "false", "0"}


def split_names(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip()


def env_int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(low, min(high, value))


def env_float(name: str, default: float, low: float, high: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    return max(low, min(high, value))


def endpoint_enabled(url: str) -> bool:
    return url.strip().lower() not in _OFF


def env_ports(name: str, default: str) -> tuple[int, ...]:
    raw = os.environ.get(name)
    text = default if raw is None or not raw.strip() else raw.strip()

    def parse(source: str) -> list[int]:
        found: list[int] = []
        for part in source.split(","):
            item = part.strip()
            if not item:
                continue
            try:
                value = int(item)
            except ValueError:
                continue
            if 1 <= value <= 65535 and value not in found:
                found.append(value)
        return found

    ports = parse(text)
    if ports:
        return tuple(ports)
    return tuple(parse(default))


@dataclass(frozen=True)
class Settings:
    bind_address: str
    port: int
    container_geth: str
    container_beacon: str
    container_validator: str
    container_mevboost: str
    geth_rpc: str
    geth_ipc: str
    beacon_api: str
    mev_boost_url: str
    data_dir: str
    http_timeout: float
    log_lines: int
    refresh_seconds: int
    ddns_hostname: str
    wan_state_path: str
    geth_p2p_ports: tuple[int, ...]
    beacon_p2p_ports: tuple[int, ...]

    def container_specs(self) -> list[dict[str, str]]:
        rows = (
            ("geth", self.container_geth),
            ("beacon", self.container_beacon),
            ("validator", self.container_validator),
            ("mevboost", self.container_mevboost),
        )
        specs: list[dict[str, str]] = []
        for role, raw in rows:
            names = split_names(raw)
            if not names:
                specs.append({"role": role, "name": "", "id": role})
                continue
            for index, name in enumerate(names):
                ident = role if index == 0 else f"{role}-{index + 1}"
                specs.append({"role": role, "name": name, "id": ident})
        return specs


def get_settings() -> Settings:
    return Settings(
        bind_address=env_str("BIND_ADDRESS", "0.0.0.0"),
        port=env_int("PORT", 8080, 1, 65535),
        container_geth=env_str("CONTAINER_GETH", "geth"),
        container_beacon=env_str("CONTAINER_BEACON", "beacon"),
        container_validator=env_str("CONTAINER_VALIDATOR", "validator"),
        container_mevboost=env_str("CONTAINER_MEVBOOST", "mev-boost"),
        geth_rpc=env_str("GETH_RPC", "http://127.0.0.1:8545"),
        geth_ipc=env_str("GETH_IPC", ""),
        beacon_api=env_str("BEACON_API", "http://127.0.0.1:5052"),
        mev_boost_url=env_str("MEV_BOOST_URL", "http://127.0.0.1:18550"),
        data_dir=env_str("DATA_DIR", ""),
        http_timeout=env_float("HTTP_TIMEOUT", 4.0, 0.5, 20.0),
        log_lines=env_int("LOG_LINES", 25, 5, 100),
        refresh_seconds=env_int("REFRESH_SECONDS", 10, 5, 120),
        ddns_hostname=env_str("DDNS_HOSTNAME", ""),
        wan_state_path=env_str("WAN_STATE_PATH", "/data/wan.json"),
        geth_p2p_ports=env_ports("GETH_P2P_PORT", "30303"),
        beacon_p2p_ports=env_ports("BEACON_P2P_PORT", "12000,13000"),
    )


def validate_bind(address: str) -> str:
    ipaddress.ip_address(address)
    return address


def iter_home_dirs(root: str) -> list[str]:
    """One level of home directories under root. No username is hardcoded."""
    if not root:
        return []
    base = "/home" if root == "/" else os.path.join(root, "home")
    try:
        names = os.listdir(base)
    except OSError:
        return []
    found: list[str] = []
    for name in sorted(names):
        if not name or name.startswith(".") or name == "lost+found":
            continue
        path = os.path.join(base, name)
        try:
            if os.path.isdir(path):
                found.append(path)
        except OSError:
            continue
        if len(found) >= 32:
            break
    return found


def host_root() -> str:
    raw = env_str("HOST_ROOT", "")
    if raw and os.path.isdir(raw):
        return "/" if raw == "/" else raw.rstrip("/")
    if os.path.isdir("/host/proc"):
        return "/host"
    return ""


def host_proc() -> str:
    raw = env_str("HOST_PROC", "")
    if raw and os.path.isdir(raw):
        return "/" if raw == "/" else raw.rstrip("/")
    root = host_root()
    if root:
        candidate = "/proc" if root == "/" else root + "/proc"
        if os.path.isdir(candidate):
            return candidate
    return "/proc"
