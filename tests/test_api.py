from fastapi.testclient import TestClient

from app.health import OK
from app.main import app


def _host():
    return {
        "error": None,
        "hostname": "validator-test",
        "lan": [{"iface": "eth0", "address": "192.168.1.10"}],
        "uptime_seconds": 90,
        "uptime_label": "1m 30s",
        "cpu": {"percent": 4.0, "level": OK},
        "memory": {"percent": 30.0, "used_label": "4.0 GB", "total_label": "16.0 GB", "level": OK},
        "load": {"m1": 0.4, "m5": 0.3, "m15": 0.2, "cpu_count": 8, "level": OK},
        "disks": [{
            "label": "blockchain",
            "path": "/host/home/validator/blockchain",
            "scope": "host",
            "free_gb": 400.0,
            "total_gb": 900.0,
            "free_label": "400.0 GB",
            "used_pct": 55.0,
            "free_pct": 45.0,
            "level": OK,
        }],
        "network": {"rx_bps": 1000, "tx_bps": 2000},
    }


def _install(monkeypatch):
    monkeypatch.setattr("app.main.collect_host", lambda settings=None: _host())
    monkeypatch.setattr("app.main.collect_containers", lambda settings=None: {
        "available": True,
        "error": None,
        "containers": [{
            "id": "geth",
            "role": "geth",
            "title": "Geth",
            "name": "geth",
            "status": "running",
            "status_label": "running",
            "level": OK,
            "logs": [],
        }],
    })

    async def network(settings=None):
        return {
            "wan": {"ip": "203.0.113.10", "source": "ipify", "stale": False, "error": None},
            "internet": {"level": OK, "online": True, "checks": [
                {"name": "Cloudflare", "host": "1.1.1.1", "port": 443, "ok": True, "latency_ms": 11.0, "error": None},
            ]},
        }

    async def chain(settings=None):
        return {
            "geth": {"configured": True, "reachable": True, "level": OK, "syncing": False, "block": 10, "peers": 3, "summary": "Synced"},
            "beacon": {"configured": True, "reachable": True, "level": OK, "synced": True, "head_slot": 5, "summary": "Synced"},
            "mev": {"configured": True, "reachable": True, "level": OK, "status_code": 200, "summary": "Builder status OK"},
        }

    monkeypatch.setattr("app.main.collect_network", network)
    monkeypatch.setattr("app.main.collect_chain", chain)


def test_health_index_and_status(monkeypatch):
    _install(monkeypatch)
    client = TestClient(app)
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    page = client.get("/")
    assert page.status_code == 200
    assert "ValidatorWatch" in page.text
    assert "/static/app.js" in page.text
    assert "Pause" not in page.text
    assert "Enable alerts" not in page.text
    assert "Alerts blocked" not in page.text
    assert "PulseChain" in page.text
    assert 'class="mark"' not in page.text
    css = client.get("/static/style.css")
    assert css.status_code == 200
    assert ".mark" not in css.text
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "paused" not in script.text
    assert "enableNotifications" not in script.text
    assert "Notification" not in script.text
    body = client.get("/api/status").json()
    assert body["summary"]["level"] == "ok"
    assert body["summary"]["title"] == "Healthy"
    assert body["network"]["wan"]["ip"] == "203.0.113.10"
    assert body["host"]["hostname"] == "validator-test"
    assert body["refresh_seconds"] == 10
    assert "Cache-Control" in client.get("/api/status").headers


def test_live_host_reading_does_not_raise():
    from app.collectors.host import collect_host

    host = collect_host()
    assert host["cpu"]["percent"] is not None
    assert 0 <= host["cpu"]["percent"] <= 100
    assert host["memory"]["total"] > 0
    assert host["disks"]
    assert host["uptime_seconds"] >= 0
