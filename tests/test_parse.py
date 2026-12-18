import asyncio
import os
import socket

from app.collectors.chain import (
    interpret_admin_peers,
    interpret_beacon_peers,
    interpret_beacon_sync,
    interpret_geth_sync,
    interpret_peer_count,
    ipc_call,
    ipc_candidates,
    is_unix_socket,
    mev_status_url,
    observe_inbound,
    reset_inbound_streak,
)
from app.collectors.containers import (
    QUIET_LOG_NOTE,
    classify_line,
    cpu_percent_from_stats,
    filter_log_lines,
    is_log_noise,
    memory_from_stats,
)
from app.collectors.network import parse_public_ip
from app.config import get_settings, validate_bind
from app.text import format_uptime, parse_docker_time, parse_hex_int


def test_hex_and_docker_time_and_uptime():
    assert parse_hex_int("0x10") == 16
    assert parse_hex_int("20") == 20
    assert parse_hex_int(False) is None
    stamp = parse_docker_time("2026-12-14T08:00:00.123456789Z")
    assert stamp is not None
    assert stamp.microsecond == 123456
    assert parse_docker_time("0001-01-01T00:00:00Z") is None
    assert format_uptime(0) == "0s"
    assert format_uptime(90) == "1m 30s"
    assert format_uptime(90000) == "1d 1h"


def test_public_ip_parser():
    assert parse_public_ip("8.8.8.8\n") == "8.8.8.8"
    assert parse_public_ip('{"ip":"1.1.1.1"}') == "1.1.1.1"
    assert parse_public_ip("10.1.1.1") is None
    assert parse_public_ip("127.0.0.1") is None
    assert parse_public_ip("<html>nope</html>") is None


def test_cpu_and_memory_math():
    stats = {
        "cpu_stats": {
            "online_cpus": 2,
            "system_cpu_usage": 200,
            "cpu_usage": {"total_usage": 150, "percpu_usage": [1, 1]},
        },
        "precpu_stats": {
            "system_cpu_usage": 100,
            "cpu_usage": {"total_usage": 100},
        },
    }
    assert cpu_percent_from_stats(stats) == 100.0
    assert cpu_percent_from_stats({"cpu_stats": {}, "precpu_stats": {}}) is None
    used, pct = memory_from_stats({"memory_stats": {"usage": 1000, "limit": 4000, "stats": {"inactive_file": 200}}})
    assert used == 800
    assert pct == 20.0
    used, pct = memory_from_stats({"memory_stats": {"usage": 1000, "limit": 1 << 60, "stats": {}}})
    assert used == 1000
    assert pct is None


def test_log_classification_skips_zero_errors():
    assert classify_line("level=info msg=ready 0 errors") == "info"
    assert classify_line("ERROR dial tcp: connection refused") == "error"
    assert classify_line("WARN peer slow") == "warn"


def test_peer_dial_noise_is_hidden_and_real_faults_stay():
    assert is_log_noise('level=error msg="Failed to reconnect to peer" error="failed to dial"')
    assert is_log_noise("failed to connect to remote peer")
    assert is_log_noise("  * [/ip4/10.1.2.3/tcp/13000] dial backoff")
    assert is_log_noise("dial tcp4 10.1.2.3:13000: connect: connection refused")
    assert is_log_noise("dial tcp4 10.0.0.1:13000: i/o timeout")
    assert not is_log_noise("ERROR database connection refused")
    assert not is_log_noise('level=error msg="Failed to broadcast attestation" error="0 peers"')
    assert not is_log_noise('level=error msg="could not connect to beacon client: connection refused"')
    assert not is_log_noise('level=fatal msg="panic: database closed"')
    assert not is_log_noise('level=info msg="Peer summary" activePeers=161')
    kept, note = filter_log_lines([
        'level=error msg="Failed to reconnect to peer"',
        "  * [/ip4/10.1.2.3/tcp/13000] dial backoff",
    ])
    assert kept == []
    assert note == QUIET_LOG_NOTE
    kept, note = filter_log_lines([
        'level=error msg="Failed to reconnect to peer"',
        'level=error msg="could not open database"',
    ])
    assert kept == ['level=error msg="could not open database"']
    assert note is None
    assert filter_log_lines([]) == ([], None)


def test_geth_and_beacon_payloads():
    assert interpret_geth_sync(False)["syncing"] is False
    syncing = interpret_geth_sync({"currentBlock": "0x10", "highestBlock": "0x20"})
    assert syncing["syncing"] is True
    assert syncing["current_block"] == 16
    assert syncing["highest_block"] == 32
    beacon = interpret_beacon_sync({"data": {
        "head_slot": "100",
        "sync_distance": "1",
        "is_syncing": False,
        "is_optimistic": False,
        "el_offline": False,
    }})
    assert beacon["head_slot"] == 100
    assert beacon["sync_distance"] == 1
    assert interpret_peer_count({"data": {"connected": "140"}}) == 140
    admin = interpret_admin_peers([
        {"network": {"inbound": True}},
        {"network": {"inbound": False}},
        {"network": {"inbound": False}},
    ])
    assert admin == {"peers": 3, "inbound": 1, "outbound": 2}
    assert interpret_admin_peers(None) is None
    assert interpret_admin_peers([{"network": {}}])["inbound"] is None
    beacon_peers = interpret_beacon_peers({"data": [
        {"state": "connected", "direction": "inbound"},
        {"state": "connected", "direction": "outbound"},
        {"state": "disconnected", "direction": "outbound"},
    ]})
    assert beacon_peers == {"peers": 2, "inbound": 1, "outbound": 1}
    assert interpret_beacon_peers({"data": {}}) is None
    reset_inbound_streak()
    assert observe_inbound("geth", 0, 4) is False
    assert observe_inbound("geth", 0, 4) is False
    assert observe_inbound("geth", 0, 4) is True
    assert observe_inbound("geth", 1, 4) is False
    assert observe_inbound("beacon", None, 3) is False
    reset_inbound_streak()
    assert mev_status_url("http://127.0.0.1:18550/") == "http://127.0.0.1:18550/eth/v1/builder/status"
    assert mev_status_url("http://127.0.0.1:18550/eth/v1/builder/status") == "http://127.0.0.1:18550/eth/v1/builder/status"


def test_settings_defaults_and_validator_list(monkeypatch):
    for name in (
        "BIND_ADDRESS", "PORT", "CONTAINER_GETH", "CONTAINER_BEACON", "CONTAINER_VALIDATOR",
        "CONTAINER_MEVBOOST", "GETH_RPC", "GETH_IPC", "BEACON_API", "MEV_BOOST_URL",
        "DATA_DIR", "HTTP_TIMEOUT", "LOG_LINES", "REFRESH_SECONDS",
        "DDNS_HOSTNAME", "WAN_STATE_PATH", "GETH_P2P_PORT", "BEACON_P2P_PORT",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = get_settings()
    assert settings.bind_address == "0.0.0.0"
    assert settings.port == 8080
    assert settings.container_mevboost == "mev-boost"
    assert settings.geth_rpc == "http://127.0.0.1:8545"
    assert settings.beacon_api == "http://127.0.0.1:5052"
    assert settings.mev_boost_url == "http://127.0.0.1:18550"
    assert settings.ddns_hostname == ""
    assert settings.wan_state_path == "/data/wan.json"
    assert settings.geth_p2p_ports == (30303,)
    assert settings.beacon_p2p_ports == (12000, 13000)
    monkeypatch.setenv("BEACON_P2P_PORT", "12000")
    assert get_settings().beacon_p2p_ports == (12000,)
    assert [spec["name"] for spec in settings.container_specs()] == ["geth", "beacon", "validator", "mev-boost"]
    monkeypatch.setenv("BIND_ADDRESS", "127.0.0.1")
    monkeypatch.setenv("CONTAINER_VALIDATOR", "validator-a, validator-b")
    monkeypatch.setenv("PORT", "99999")
    monkeypatch.setenv("REFRESH_SECONDS", "1")
    adjusted = get_settings()
    assert adjusted.bind_address == "127.0.0.1"
    names = [spec["name"] for spec in adjusted.container_specs() if spec["role"] == "validator"]
    assert names == ["validator-a", "validator-b"]
    assert adjusted.port == 65535
    assert adjusted.refresh_seconds == 5
    validate_bind("0.0.0.0")
    validate_bind("127.0.0.1")
    try:
        validate_bind("localhost")
    except ValueError:
        return
    raise AssertionError("localhost must not be accepted as a bind address")


def test_ipc_socket_roundtrip_and_discovery():
    asyncio.run(_ipc_roundtrip())
    root = "/tmp/vw-ipc-root"
    path = os.path.join(root, "home/operator/blockchain/geth.ipc")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(path)
    try:
        assert is_unix_socket(path)
        assert path in ipc_candidates(root)
    finally:
        sock.close()
        os.unlink(path)


async def _ipc_roundtrip():
    path = "/tmp/vw-test-ipc.sock"
    if os.path.exists(path):
        os.unlink(path)

    async def handle(reader, writer):
        data = await reader.read(4096)
        assert b"eth_blockNumber" in data
        writer.write(b'{"jsonrpc":"2.0","id":1,"result":"0x10"}\n')
        await writer.drain()
        writer.close()

    server = await asyncio.start_unix_server(handle, path=path)
    try:
        body = await ipc_call(path, {"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []}, 2)
        assert body["result"] == "0x10"
    finally:
        server.close()
        await server.wait_closed()
        if os.path.exists(path):
            os.unlink(path)
