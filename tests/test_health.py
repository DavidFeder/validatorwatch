from app.health import (
    CRIT,
    OK,
    UNKNOWN,
    WARN,
    banner_level,
    beacon_level,
    beacon_synced,
    build_summary,
    container_level,
    cpu_level,
    disk_level,
    internet_level,
    mem_level,
)


def test_disk_and_resource_thresholds():
    assert disk_level(10) == OK
    assert disk_level(85) == WARN
    assert disk_level(96) == CRIT
    assert disk_level(None) == UNKNOWN
    assert cpu_level(84.9) == OK
    assert mem_level(95) == CRIT


def test_container_status_colors():
    assert container_level("running", 0) == OK
    assert container_level("running", 5) == WARN
    assert container_level("running", 0, "unhealthy") == WARN
    assert container_level("restarting") == WARN
    assert container_level("exited") == CRIT
    assert container_level("missing") == CRIT
    assert container_level("unknown") == UNKNOWN


def test_internet_level_partial_and_slow():
    assert internet_level([{"ok": True, "latency_ms": 12}, {"ok": True, "latency_ms": 20}]) == OK
    assert internet_level([{"ok": True, "latency_ms": 12}, {"ok": False}]) == WARN
    assert internet_level([{"ok": False}, {"ok": False}]) == CRIT
    assert internet_level([{"ok": True, "latency_ms": 800}, {"ok": True, "latency_ms": 900}]) == WARN
    assert internet_level([]) == UNKNOWN


def test_beacon_distance_and_sync_flag():
    assert beacon_level(reachable=False, is_syncing=None, sync_distance=None, el_offline=None, is_optimistic=None) == UNKNOWN
    assert beacon_level(reachable=True, is_syncing=False, sync_distance=1, el_offline=False, is_optimistic=False) == OK
    assert beacon_level(reachable=True, is_syncing=False, sync_distance=4, el_offline=False, is_optimistic=False) == WARN
    assert beacon_level(reachable=True, is_syncing=True, sync_distance=0, el_offline=False, is_optimistic=False) == WARN
    assert beacon_level(reachable=True, is_syncing=False, sync_distance=40, el_offline=False, is_optimistic=False) == CRIT
    assert beacon_level(reachable=True, is_syncing=False, sync_distance=0, el_offline=True, is_optimistic=False) == CRIT
    assert beacon_synced(reachable=True, is_syncing=False, sync_distance=1, el_offline=False) is True
    assert beacon_synced(reachable=True, is_syncing=False, sync_distance=3, el_offline=False) is False
    assert beacon_synced(reachable=False, is_syncing=False, sync_distance=0, el_offline=False) is None


def test_banner_ignores_unknown_when_the_host_is_ok():
    assert banner_level([OK, UNKNOWN, UNKNOWN]) == OK
    assert banner_level([OK, WARN]) == WARN
    assert banner_level([WARN, CRIT]) == CRIT
    assert banner_level([UNKNOWN]) == UNKNOWN


def _host(disk_pct=20, scope="host"):
    return {
        "error": None,
        "cpu": {"percent": 10, "level": OK},
        "memory": {"percent": 20, "level": OK},
        "load": {"m1": 0.2, "cpu_count": 8, "level": OK},
        "disks": [{
            "label": "blockchain",
            "path": "/data",
            "scope": scope,
            "used_pct": disk_pct,
            "level": disk_level(disk_pct) if scope == "host" else UNKNOWN,
        }],
    }


def test_summary_alerts_and_healthy_banner():
    host = _host()
    containers = {"available": True, "error": None, "containers": [
        {"title": "Geth", "name": "geth", "status": "running", "status_label": "running", "level": OK},
    ]}
    network = {"internet": {"level": OK, "online": True, "checks": []}}
    chain = {
        "geth": {"level": OK, "syncing": False, "reachable": True},
        "beacon": {"level": OK, "reachable": True, "synced": True},
        "mev": {"level": OK},
    }
    summary = build_summary(host, containers, network, chain)
    assert summary["level"] == OK
    assert summary["title"] == "Healthy"
    assert summary["alerts"] == []


def test_summary_reports_down_container_full_disk_and_unsynced_beacon():
    host = _host(disk_pct=91)
    containers = {"available": True, "containers": [
        {"title": "Geth", "name": "geth", "status": "exited", "status_label": "exited (1)", "level": CRIT},
    ]}
    network = {"internet": {"level": CRIT, "online": False}}
    chain = {
        "geth": {"level": WARN, "syncing": True, "reachable": True},
        "beacon": {"level": CRIT, "reachable": True, "synced": False},
        "mev": {"level": UNKNOWN},
    }
    summary = build_summary(host, containers, network, chain)
    assert summary["level"] == CRIT
    assert "blockchain is 91% full" in summary["alerts"]
    assert "Geth is exited (1)" in summary["alerts"]
    assert "Internet unreachable" in summary["alerts"]
    assert "Execution client is still syncing" in summary["alerts"]
    assert "Beacon is not synced" in summary["alerts"]


def test_container_filesystem_does_not_page():
    host = _host(disk_pct=99, scope="container")
    summary = build_summary(
        host,
        {"available": False, "error": "Docker socket is not available, so container status is unknown.", "containers": []},
        {"internet": {"level": OK}},
        {"geth": {"level": UNKNOWN, "syncing": None}, "beacon": {"level": UNKNOWN, "reachable": False}, "mev": {"level": UNKNOWN}},
    )
    assert summary["alerts"] == []
    assert summary["level"] == OK
    assert "Docker socket" in summary["notes"][0]


def _healthy(network):
    return build_summary(
        _host(),
        {"available": True, "containers": [{"title": "Geth", "level": OK, "status_label": "running"}]},
        network,
        {
            "geth": {"level": OK, "syncing": False, "reachable": True},
            "beacon": {"level": OK, "reachable": True, "synced": True},
            "mev": {"level": OK},
        },
    )


def test_recent_ip_change_is_an_alert_and_an_old_change_is_a_note():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    recent = (now - timedelta(minutes=9)).isoformat()
    expired = (now - timedelta(minutes=11)).isoformat()
    fresh = _healthy({
        "internet": {"level": OK},
        "wan": {"ip": "203.0.113.20", "previous": "203.0.113.10", "changed_at": recent, "change_count": 1},
        "ddns": {"configured": False, "level": UNKNOWN},
    })
    assert fresh["level"] == WARN
    assert "Public IP changed from 203.0.113.10 to 203.0.113.20" in fresh["alerts"]
    assert fresh["alerts"][0] in fresh["notes"]
    old = _healthy({
        "internet": {"level": OK},
        "wan": {"ip": "203.0.113.20", "previous": "203.0.113.10", "changed_at": expired, "change_count": 1},
        "ddns": {"configured": False, "level": UNKNOWN},
    })
    assert old["level"] == OK
    assert old["alerts"] == []
    assert "Public IP changed from 203.0.113.10 to 203.0.113.20" in old["notes"]


def test_hostname_mismatch_stays_yellow_and_dns_failure_is_a_note():
    mismatch = _healthy({
        "internet": {"level": OK},
        "wan": {"ip": "203.0.113.10", "previous": None, "change_count": 0},
        "ddns": {"configured": True, "hostname": "home.ddns.net", "level": WARN, "matches": False},
    })
    assert mismatch["level"] == WARN
    assert mismatch["alerts"] == ["Public IP does not match home.ddns.net"]
    assert "Internet unreachable" not in mismatch["alerts"]
    failed = _healthy({
        "internet": {"level": OK},
        "ddns": {"configured": True, "hostname": "home.ddns.net", "level": UNKNOWN, "error": "lookup timed out"},
    })
    assert failed["level"] == OK
    assert failed["alerts"] == []
    assert "home.ddns.net: lookup timed out" in failed["notes"]
    off = _healthy({"internet": {"level": OK}, "ddns": {"configured": False, "level": UNKNOWN}})
    assert off["level"] == OK
    assert off["alerts"] == []
    assert off["notes"] == []


def test_no_inbound_peers_warns_with_the_configured_ports():
    summary = build_summary(
        _host(),
        {"available": True, "containers": [{"title": "Geth", "level": OK, "status_label": "running"}]},
        {"internet": {"level": OK}},
        {
            "geth": {"level": OK, "syncing": False, "reachable": True, "inbound_warn": True, "p2p_ports": [30303]},
            "beacon": {"level": OK, "reachable": True, "synced": True, "inbound_warn": True, "p2p_ports": [12000, 13000]},
            "mev": {"level": OK},
        },
    )
    assert summary["level"] == WARN
    assert summary["alerts"] == ["No inbound peers – check port forwarding on 30303 / 12000 / 13000"]
    quiet = build_summary(
        _host(),
        {"available": True, "containers": [{"title": "Geth", "level": OK, "status_label": "running"}]},
        {"internet": {"level": OK}},
        {
            "geth": {"level": OK, "syncing": False, "reachable": True, "inbound_warn": False, "peers": None, "p2p_ports": [30303]},
            "beacon": {"level": UNKNOWN, "reachable": False, "synced": None, "p2p_ports": [12000]},
            "mev": {"level": OK},
        },
    )
    assert quiet["level"] == OK
    assert quiet["alerts"] == []
