import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

from app.collectors import network
from app.collectors.network import (
    _wan_fallback,
    ddns_verdict,
    observe_public_ip,
    reset_wan_cache,
)


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 14, 9, minute, tzinfo=timezone.utc)


def test_first_sample_is_a_baseline_and_a_later_change_is_stored(tmp_path):
    reset_wan_cache()
    path = str(tmp_path / "wan.json")
    first = observe_public_ip("203.0.113.10", path, _at(0))
    assert first["previous"] is None
    assert first["changed_at"] is None
    assert first["change_count"] == 0
    assert first["stable_since"].startswith("2026-12-14T09:00:00")

    same = observe_public_ip("203.0.113.10", path, _at(5))
    assert same["change_count"] == 0
    assert same["stable_since"] == first["stable_since"]

    changed = observe_public_ip("203.0.113.20", path, _at(10))
    assert changed["previous"] == "203.0.113.10"
    assert changed["change_count"] == 1
    assert changed["changed_at"].startswith("2026-12-14T09:10:00")

    saved = json.loads((tmp_path / "wan.json").read_text(encoding="utf-8"))
    assert saved["current"] == "203.0.113.20"
    assert saved["previous"] == "203.0.113.10"
    reset_wan_cache()
    reloaded = observe_public_ip("203.0.113.20", path, _at(15))
    assert reloaded["change_count"] == 1
    assert reloaded["previous"] == "203.0.113.10"
    moved = observe_public_ip("198.51.100.8", path, _at(20))
    assert moved["previous"] == "203.0.113.20"
    assert moved["change_count"] == 2
    reset_wan_cache()


def test_stale_fallback_does_not_record_a_new_address(tmp_path):
    reset_wan_cache()
    path = str(tmp_path / "wan.json")
    observe_public_ip("203.0.113.10", path, _at(0))
    network._WAN["ip"] = "198.51.100.9"
    network._WAN["source"] = "ipify"
    network._WAN["at"] = time.time()
    payload = _wan_fallback("ipify down", path)
    assert payload["stale"] is True
    assert payload["ip"] == "198.51.100.9"
    assert payload["previous"] is None
    assert payload["change_count"] == 0
    saved = json.loads((tmp_path / "wan.json").read_text(encoding="utf-8"))
    assert saved["current"] == "203.0.113.10"
    assert saved["change_count"] == 0
    reset_wan_cache()


def test_ddns_match_mismatch_and_failures():
    assert ddns_verdict("", ["203.0.113.10"], "203.0.113.10", None, None, True) == {
        "configured": False,
        "level": "unknown",
    }
    match = ddns_verdict(
        "home.ddns.net",
        ["1.1.1.1", "8.8.8.8"],
        "8.8.8.8",
        None,
        "2026-12-14T09:00:00+00:00",
        True,
    )
    assert match["matches"] is True
    assert match["level"] == "ok"
    mismatch = ddns_verdict("home.ddns.net", ["1.1.1.1"], "8.8.8.8", None, None, True)
    assert mismatch["matches"] is False
    assert mismatch["level"] == "warn"
    failed = ddns_verdict("home.ddns.net", [], None, "lookup timed out", None, True)
    assert failed["level"] == "unknown"
    assert failed["error"] == "lookup timed out"
    private = ddns_verdict("home.ddns.net", ["192.168.1.1"], "8.8.8.8", None, None, True)
    assert private["level"] == "unknown"
    assert private["error"] == "hostname resolved to a private address"
    waiting = ddns_verdict("home.ddns.net", ["8.8.8.8"], "8.8.8.8", None, None, False)
    assert waiting["matches"] is None
    assert waiting["level"] == "unknown"
    assert waiting["error"] is None
    v6 = ddns_verdict("home.ddns.net", ["8.8.8.8"], "2606:4700:4700::1111", None, None, True)
    assert v6["matches"] is None
    assert v6["level"] == "unknown"


def test_ddns_lookup_is_cached_for_a_minute(monkeypatch):
    reset_wan_cache()
    calls = {"n": 0}

    def fake(_hostname):
        calls["n"] += 1
        return ["8.8.8.8", "1.1.1.1"]

    monkeypatch.setattr(network, "resolve_ipv4", fake)

    async def run():
        first = await network._ddns("home.ddns.net", "1.1.1.1", True)
        second = await network._ddns("home.ddns.net", "9.9.9.9", True)
        return first, second

    first, second = asyncio.run(run())
    assert calls["n"] == 1
    assert first["matches"] is True
    assert first["level"] == "ok"
    assert second["matches"] is False
    assert second["level"] == "warn"
    reset_wan_cache()


def test_fresh_public_ip_is_reused_for_a_minute(tmp_path):
    reset_wan_cache()
    path = str(tmp_path / "wan.json")

    class FakeResponse:
        status_code = 200
        text = "8.8.8.8\n"

    class FakeClient:
        def __init__(self):
            self.calls = 0

        async def get(self, url):
            self.calls += 1
            return FakeResponse()

    settings = type("S", (), {"wan_state_path": path})()
    client = FakeClient()

    async def run():
        first = await network._wan(client, settings)
        second = await network._wan(client, settings)
        network._WAN["at"] = time.time() - 120
        third = await network._wan(client, settings)
        return first, second, third

    first, second, third = asyncio.run(run())
    assert client.calls == 2
    assert first["ip"] == "8.8.8.8"
    assert first["stale"] is False
    assert second["ip"] == "8.8.8.8"
    assert third["ip"] == "8.8.8.8"
    reset_wan_cache()


def test_change_window_is_about_ten_minutes():
    from app.health import wan_change_is_recent

    now = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(minutes=9)).isoformat()
    expired = (now - timedelta(minutes=11)).isoformat()
    assert wan_change_is_recent(recent, now) is True
    assert wan_change_is_recent(expired, now) is False
    assert wan_change_is_recent(None, now) is False
