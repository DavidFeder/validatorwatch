"""Execution, beacon, and mev-boost checks.

Unreachable endpoints become "unknown" cards. On hosts where geth has no
HTTP port, a detected geth.ipc socket is tried after HTTP fails. Set
GETH_IPC to force the socket and skip HTTP.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat

import httpx

from app.config import Settings, endpoint_enabled, get_settings, host_root, iter_home_dirs
from app.health import (
    UNKNOWN,
    beacon_level,
    beacon_synced,
    geth_level,
    mev_level,
)
from app.text import parse_hex_int, short_error

_IPC_TAILS = (
    "blockchain/geth.ipc",
    "var/lib/go-pulse/geth.ipc",
    "var/lib/geth/geth.ipc",
)


def is_unix_socket(path: str) -> bool:
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return False
    return stat.S_ISSOCK(mode)


def _under(base: str, tail: str) -> str:
    if base == "/":
        return "/" + tail
    return os.path.join(base, tail)


def ipc_candidates(root: str) -> list[str]:
    """Sockets under the host root, including each home directory's blockchain folder."""
    bases: list[str] = []
    if root:
        bases.append(root)
    if "/" not in bases:
        bases.append("/")
    paths: list[str] = []
    for base in bases:
        for tail in _IPC_TAILS:
            paths.append(_under(base, tail))
        for home in iter_home_dirs(base):
            paths.append(os.path.join(home, "blockchain", "geth.ipc"))
    found: list[str] = []
    for path in paths:
        if path not in found and is_unix_socket(path):
            found.append(path)
    return found


async def ipc_call(path: str, payload: object, timeout: float) -> object:
    message = json.dumps(payload).encode() + b"\n"
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path), timeout)
    try:
        writer.write(message)
        await writer.drain()
        buf = b""
        while len(buf) < 2_000_000:
            try:
                chunk = await asyncio.wait_for(reader.read(65536), timeout)
            except asyncio.TimeoutError:
                break
            if not chunk:
                break
            buf += chunk
            try:
                return json.loads(buf.decode())
            except json.JSONDecodeError:
                continue
        raise RuntimeError("empty IPC response")
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def collect_chain(settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    timeout = httpx.Timeout(settings.http_timeout)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            geth, beacon, mev = await asyncio.gather(
                _geth(client, settings),
                _beacon(client, settings),
                _mev(client, settings),
            )
    except Exception as exc:  # noqa: BLE001
        message = short_error(exc)
        geth = _geth_shell(False, message)
        beacon = _beacon_shell(False, message)
        mev = _mev_shell(True, False, message)
    _annotate(geth, "geth", list(settings.geth_p2p_ports))
    _annotate(beacon, "beacon", list(settings.beacon_p2p_ports))
    return {"geth": geth, "beacon": beacon, "mev": mev}


def _annotate(row: dict, role: str, ports: list[int]) -> None:
    row["p2p_ports"] = ports
    row.setdefault("peers_inbound", None)
    row.setdefault("peers_outbound", None)
    row.setdefault("inbound_warn", False)
    if not row.get("reachable"):
        observe_inbound(role, None, None)


def interpret_geth_sync(result: object) -> dict:
    if result is False:
        return {"syncing": False, "current_block": None, "highest_block": None}
    if isinstance(result, dict):
        return {
            "syncing": True,
            "current_block": parse_hex_int(result.get("currentBlock")),
            "highest_block": parse_hex_int(result.get("highestBlock")),
        }
    return {"syncing": None, "current_block": None, "highest_block": None}


def interpret_beacon_sync(body: object) -> dict:
    data = body.get("data") if isinstance(body, dict) else None
    data = data or {}

    def as_bool(value: object) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            if value.lower() == "true":
                return True
            if value.lower() == "false":
                return False
        return None

    def as_int(value: object) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None

    return {
        "head_slot": as_int(data.get("head_slot")),
        "sync_distance": as_int(data.get("sync_distance")),
        "is_syncing": as_bool(data.get("is_syncing")),
        "is_optimistic": as_bool(data.get("is_optimistic")),
        "el_offline": as_bool(data.get("el_offline")),
    }


def interpret_peer_count(body: object) -> int | None:
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return None
    raw = data.get("connected")
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


# Directional samples must repeat before the port-forward hint is shown.
INBOUND_WARN_STREAK = 3
_INBOUND_STREAK = {"geth": 0, "beacon": 0}


def reset_inbound_streak() -> None:
    _INBOUND_STREAK["geth"] = 0
    _INBOUND_STREAK["beacon"] = 0


def observe_inbound(role: str, inbound: int | None, outbound: int | None) -> bool:
    """True after several checks with outbound peers and no inbound peers."""
    if role not in _INBOUND_STREAK:
        return False
    if inbound is None or outbound is None:
        _INBOUND_STREAK[role] = 0
        return False
    if outbound > 0 and inbound == 0:
        _INBOUND_STREAK[role] += 1
    else:
        _INBOUND_STREAK[role] = 0
    return _INBOUND_STREAK[role] >= INBOUND_WARN_STREAK


def interpret_admin_peers(result: object) -> dict | None:
    """Direction from geth admin_peers. None when the reply is not a peer list."""
    if not isinstance(result, list):
        return None
    inbound = 0
    outbound = 0
    directional = True
    for peer in result:
        network = peer.get("network") if isinstance(peer, dict) else None
        flag = network.get("inbound") if isinstance(network, dict) else None
        if flag is True:
            inbound += 1
        elif flag is False:
            outbound += 1
        else:
            directional = False
    if not directional:
        return {"peers": len(result), "inbound": None, "outbound": None}
    return {"peers": len(result), "inbound": inbound, "outbound": outbound}


def interpret_beacon_peers(body: object) -> dict | None:
    """Direction from /eth/v1/node/peers. Counts connected peers only."""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return None
    inbound = 0
    outbound = 0
    connected = 0
    directional = True
    for peer in data:
        if not isinstance(peer, dict):
            directional = False
            connected += 1
            continue
        state = str(peer.get("state") or "connected").lower()
        if state != "connected":
            continue
        connected += 1
        direction = str(peer.get("direction") or "").lower()
        if direction == "inbound":
            inbound += 1
        elif direction == "outbound":
            outbound += 1
        else:
            directional = False
    if not directional:
        return {"peers": connected, "inbound": None, "outbound": None}
    return {"peers": connected, "inbound": inbound, "outbound": outbound}


def _apply_peers(row: dict, role: str, directed: dict | None, total: int | None) -> None:
    if directed is not None:
        row["peers"] = directed["peers"]
        row["peers_inbound"] = directed["inbound"]
        row["peers_outbound"] = directed["outbound"]
    else:
        row["peers"] = total
        row["peers_inbound"] = None
        row["peers_outbound"] = None
    row["inbound_warn"] = observe_inbound(role, row["peers_inbound"], row["peers_outbound"])


async def _rpc(client: httpx.AsyncClient, url: str, method: str) -> object:
    response = await client.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": []})
    response.raise_for_status()
    body = response.json()
    if isinstance(body, dict) and body.get("error"):
        err = body["error"]
        message = err.get("message") if isinstance(err, dict) else str(err)
        raise RuntimeError(message or "RPC error")
    if not isinstance(body, dict):
        raise RuntimeError("RPC reply was not an object")
    return body.get("result")


def _http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        text = str(exc).lower()
        if "refused" in text or "111" in text:
            return "connection refused"
        return "unreachable"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return short_error(exc)


def _geth_shell(configured: bool, error: str | None, via: str = "http") -> dict:
    return {
        "configured": configured,
        "reachable": False,
        "level": UNKNOWN,
        "via": via,
        "syncing": None,
        "synced": None,
        "current_block": None,
        "highest_block": None,
        "block": None,
        "peers": None,
        "peers_inbound": None,
        "peers_outbound": None,
        "inbound_warn": False,
        "p2p_ports": [],
        "error": error,
        "summary": "Disabled" if not configured else (error or "No answer"),
    }


def _fill_geth(base: dict) -> dict:
    if not base["reachable"]:
        base["summary"] = "Disabled" if not base["configured"] else (base.get("error") or "No answer")
        base["level"] = UNKNOWN
        return base
    base["level"] = geth_level(True, base.get("syncing"))
    base["synced"] = False if base.get("syncing") else (True if base.get("syncing") is False else None)
    bits: list[str] = []
    if base.get("syncing") is True:
        bits.append("Syncing")
        if base.get("current_block") is not None and base.get("highest_block") is not None:
            bits.append(f"{base['current_block']} / {base['highest_block']}")
    elif base.get("syncing") is False:
        bits.append("Synced")
    if base.get("block") is not None:
        bits.append(f"block {base['block']}")
    if base.get("via") == "ipc":
        bits.append("IPC")
    base["summary"] = " · ".join(bits) or "Reachable"
    return base


async def _geth(client: httpx.AsyncClient, settings: Settings) -> dict:
    explicit_ipc = settings.geth_ipc.strip()
    if explicit_ipc:
        return await _geth_ipc(explicit_ipc, settings.http_timeout)
    http_result = None
    if endpoint_enabled(settings.geth_rpc):
        http_result = await _geth_http(client, settings.geth_rpc)
        if http_result.get("reachable"):
            return http_result
    elif not explicit_ipc:
        http_result = _geth_shell(False, None)
    for path in ipc_candidates(host_root()):
        via_ipc = await _geth_ipc(path, settings.http_timeout)
        if via_ipc.get("reachable"):
            return via_ipc
    if http_result is not None:
        return http_result
    return _geth_shell(False, "no execution RPC")


async def _geth_http(client: httpx.AsyncClient, url: str) -> dict:
    methods = ("eth_syncing", "net_peerCount", "eth_blockNumber", "admin_peers")
    results = await asyncio.gather(*[_try_rpc(client, url, method) for method in methods])
    values = [item[0] for item in results]
    errors = [item[1] for item in results if item[1]]
    if all(item[1] for item in results[:3]):
        row = _geth_shell(True, errors[0] if errors else "No answer")
        row["url"] = url
        return row
    sync = interpret_geth_sync(values[0] if results[0][1] is None else None)
    core_errors = [item[1] for item in results[:3] if item[1]]
    row = _geth_shell(True, "; ".join(dict.fromkeys(core_errors)) or None)
    row["reachable"] = True
    row["url"] = url
    row["via"] = "http"
    row.update(sync)
    directed = interpret_admin_peers(values[3]) if results[3][1] is None else None
    total = parse_hex_int(values[1]) if results[1][1] is None else None
    _apply_peers(row, "geth", directed, total)
    if results[2][1] is None:
        row["block"] = parse_hex_int(values[2])
    return _fill_geth(row)


async def _try_rpc(client: httpx.AsyncClient, url: str, method: str) -> tuple[object, str | None]:
    try:
        return await _rpc(client, url, method), None
    except Exception as exc:  # noqa: BLE001
        return None, _http_error(exc)


async def _geth_ipc(path: str, timeout: float) -> dict:
    if not is_unix_socket(path):
        row = _geth_shell(True, f"IPC socket not found: {path}", via="ipc")
        row["url"] = path
        return row
    payload = [
        {"jsonrpc": "2.0", "id": 1, "method": "eth_syncing", "params": []},
        {"jsonrpc": "2.0", "id": 2, "method": "net_peerCount", "params": []},
        {"jsonrpc": "2.0", "id": 3, "method": "eth_blockNumber", "params": []},
    ]
    try:
        body = await ipc_call(path, payload, timeout)
    except Exception as exc:  # noqa: BLE001
        row = _geth_shell(True, short_error(exc), via="ipc")
        row["url"] = path
        return row
    by_id: dict[int, object] = {}
    rows = body if isinstance(body, list) else [body]
    for item in rows:
        if isinstance(item, dict) and "id" in item:
            by_id[int(item["id"])] = item.get("result")
    if 1 not in by_id and 2 not in by_id and 3 not in by_id:
        row = _geth_shell(True, "IPC reply had no results", via="ipc")
        row["url"] = path
        return row
    sync = interpret_geth_sync(by_id.get(1))
    row = _geth_shell(True, None, via="ipc")
    row["reachable"] = True
    row["url"] = path
    row.update(sync)
    directed = await _admin_via_ipc(path, timeout)
    _apply_peers(row, "geth", directed, parse_hex_int(by_id.get(2)))
    row["block"] = parse_hex_int(by_id.get(3))
    return _fill_geth(row)


async def _admin_via_ipc(path: str, timeout: float) -> dict | None:
    try:
        body = await ipc_call(
            path,
            {"jsonrpc": "2.0", "id": 1, "method": "admin_peers", "params": []},
            timeout,
        )
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(body, dict) or body.get("error"):
        return None
    return interpret_admin_peers(body.get("result"))


def _beacon_shell(configured: bool, error: str | None) -> dict:
    return {
        "configured": configured,
        "reachable": False,
        "level": UNKNOWN,
        "synced": None,
        "head_slot": None,
        "sync_distance": None,
        "is_syncing": None,
        "is_optimistic": None,
        "el_offline": None,
        "peers": None,
        "peers_inbound": None,
        "peers_outbound": None,
        "inbound_warn": False,
        "p2p_ports": [],
        "error": error,
        "summary": "Disabled" if not configured else (error or "No answer"),
    }


async def _beacon(client: httpx.AsyncClient, settings: Settings) -> dict:
    if not endpoint_enabled(settings.beacon_api):
        return _beacon_shell(False, None)
    base = settings.beacon_api.rstrip("/")
    (sync_body, sync_err), (list_body, list_err) = await asyncio.gather(
        _get_json(client, base + "/eth/v1/node/syncing"),
        _get_json(client, base + "/eth/v1/node/peers"),
    )
    directed = interpret_beacon_peers(list_body) if list_err is None else None
    count_body = None
    count_err = None
    if directed is None:
        count_body, count_err = await _get_json(client, base + "/eth/v1/node/peer_count")
    if sync_err and list_err and count_err:
        return _beacon_shell(True, sync_err)
    parsed = interpret_beacon_sync(sync_body or {})
    total = interpret_peer_count(count_body or {})
    row = _beacon_shell(True, sync_err or (None if directed or total is not None else (list_err or count_err)))
    row["reachable"] = True
    row["url"] = base
    row.update(parsed)
    _apply_peers(row, "beacon", directed, total)
    row["synced"] = beacon_synced(
        reachable=True,
        is_syncing=row["is_syncing"],
        sync_distance=row["sync_distance"],
        el_offline=row["el_offline"],
    )
    row["level"] = beacon_level(
        reachable=True,
        is_syncing=row["is_syncing"],
        sync_distance=row["sync_distance"],
        el_offline=row["el_offline"],
        is_optimistic=row["is_optimistic"],
    )
    bits: list[str] = []
    if row["el_offline"]:
        bits.append("Execution offline")
    elif row["synced"] is True:
        bits.append("Synced")
    elif row["is_syncing"]:
        bits.append("Syncing")
    elif row["synced"] is False:
        bits.append("Not synced")
    if row["sync_distance"] is not None:
        bits.append(f"distance {row['sync_distance']}")
    if row["is_optimistic"]:
        bits.append("optimistic")
    row["summary"] = " · ".join(bits) or "Reachable"
    return row


async def _get_json(client: httpx.AsyncClient, url: str) -> tuple[dict | None, str | None]:
    try:
        response = await client.get(url)
        response.raise_for_status()
        body = response.json()
    except Exception as exc:  # noqa: BLE001
        return None, _http_error(exc)
    if not isinstance(body, dict):
        return None, "unexpected beacon reply"
    return body, None


def _mev_shell(configured: bool, reachable: bool, error: str | None, code: int | None = None) -> dict:
    level = mev_level(configured, reachable, code)
    if not configured:
        summary = "Disabled"
    elif not reachable:
        summary = error or "No answer"
    elif code in {200, 204}:
        summary = "Builder status OK"
    else:
        summary = f"HTTP {code}" if code else (error or "Unexpected reply")
    return {
        "configured": configured,
        "reachable": reachable,
        "level": level,
        "status_code": code,
        "error": error,
        "summary": summary,
    }


def mev_status_url(base: str) -> str:
    trimmed = base.rstrip("/")
    suffix = "/eth/v1/builder/status"
    if trimmed.endswith(suffix):
        return trimmed
    return trimmed + suffix


async def _mev(client: httpx.AsyncClient, settings: Settings) -> dict:
    if not endpoint_enabled(settings.mev_boost_url):
        return _mev_shell(False, False, None)
    url = mev_status_url(settings.mev_boost_url)
    try:
        response = await client.get(url)
    except Exception as exc:  # noqa: BLE001
        row = _mev_shell(True, False, _http_error(exc))
        row["url"] = url
        return row
    ok = response.status_code in {200, 204}
    row = _mev_shell(True, True, None if ok else f"HTTP {response.status_code}", response.status_code)
    row["url"] = url
    return row
