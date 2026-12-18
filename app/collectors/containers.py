"""Docker inspect, stats, and a short log tail for the validator containers."""

from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from app.config import Settings, get_settings
from app.health import UNKNOWN, container_level
from app.text import format_bytes, format_uptime, parse_docker_time, role_title, short_error

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ERROR = re.compile(r"\b(fatal|panic|crit(?:ical)?|error|exception)\b", re.I)
_WARN = re.compile(r"\bwarn(?:ing)?\b", re.I)
_BENIGN = re.compile(r"\b0 errors?\b", re.I)

# Routine peer-dial noise, matched case-insensitively as substrings.
# Add a phrase here when a new dial failure starts filling the log cards.
# Attestation, database, crash, and local-client lines are kept below.
_LOG_NOISE = (
    "failed to connect to remote peer",
    "failed to connect to peer",
    "failed to reconnect to peer",
    "dial backoff",
    "all dials failed",
    "failed to dial",
    "connection reset by peer",
)
# "connection refused" and "i/o timeout" are only noise on a peer dial.
_DIAL_FAILURE = re.compile(
    r"dial tcp\d?.*(?:connection refused|i/o timeout|network is unreachable|no route to host)",
    re.I,
)
_KEEP_LOG = (
    "attest",
    "beacon node",
    "beacon client",
    "execution client",
    "engine api",
    "jwt",
    "database",
    "leveldb",
    "pebble",
    "panic",
    "fatal",
    "slashing",
    "doppelganger",
    "failed to broadcast",
    "failed to submit",
    "could not publish",
    "checkpoint",
)
QUIET_LOG_NOTE = "No recent actionable log lines"

_DOCKER = None
_DOCKER_LOCK = threading.Lock()


def _docker_client(docker_mod):
    global _DOCKER
    with _DOCKER_LOCK:
        if _DOCKER is None:
            _DOCKER = docker_mod.from_env(timeout=5)
        return _DOCKER


def _drop_docker_client() -> None:
    global _DOCKER
    with _DOCKER_LOCK:
        client = _DOCKER
        _DOCKER = None
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def is_log_noise(line: str) -> bool:
    """True for routine peer-dial failures. Real faults stay visible."""
    text = line.lower()
    if any(part in text for part in _KEEP_LOG):
        return False
    if any(part in text for part in _LOG_NOISE):
        return True
    if "connection refused" in text and any(
        part in text for part in ("peer", "/ip4/", "/ip6/", "/p2p/", "enode://", "dial tcp")
    ):
        return True
    return _DIAL_FAILURE.search(line) is not None


def filter_log_lines(lines: list[str]) -> tuple[list[str], str | None]:
    """Drop peer-dial noise from one tail. An all-noise tail gets a short note."""
    kept = [line for line in lines if not is_log_noise(line)]
    if lines and not kept:
        return [], QUIET_LOG_NOTE
    return kept, None


def cpu_percent_from_stats(stats: dict) -> float | None:
    try:
        cpu = stats["cpu_stats"]
        pre = stats["precpu_stats"]
        pre_total = int((pre.get("cpu_usage") or {}).get("total_usage") or 0)
        total = int((cpu.get("cpu_usage") or {}).get("total_usage") or 0)
        system = int(cpu.get("system_cpu_usage") or 0)
        pre_system = int(pre.get("system_cpu_usage") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    if pre_total <= 0:
        return None
    cpu_delta = total - pre_total
    system_delta = system - pre_system
    if cpu_delta < 0 or system_delta <= 0:
        return None
    online = cpu.get("online_cpus") or len((cpu.get("cpu_usage") or {}).get("percpu_usage") or []) or 1
    try:
        online = int(online)
    except (TypeError, ValueError):
        online = 1
    if online <= 0:
        online = 1
    return round((cpu_delta / system_delta) * online * 100.0, 1)


def memory_from_stats(stats: dict) -> tuple[int | None, float | None]:
    mem = stats.get("memory_stats") or {}
    try:
        usage = int(mem.get("usage"))
        limit = int(mem.get("limit") or 0)
    except (TypeError, ValueError):
        return None, None
    cache = 0
    inner = mem.get("stats") or {}
    for key in ("inactive_file", "cache"):
        try:
            if inner.get(key) is not None:
                cache = int(inner[key])
                break
        except (TypeError, ValueError):
            continue
    used = max(0, usage - cache)
    if limit <= 0 or limit > (1 << 50):
        return used, None
    return used, round(used / limit * 100.0, 1)


def classify_line(line: str) -> str:
    if _BENIGN.search(line):
        return "info"
    if _ERROR.search(line):
        return "error"
    if _WARN.search(line):
        return "warn"
    return "info"


def collect_containers(settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    specs = settings.container_specs()
    try:
        import docker
        from docker.errors import DockerException, NotFound
    except Exception as exc:  # noqa: BLE001
        return _unavailable(specs, short_error(exc))
    client = _docker_client(docker)
    try:
        client.ping()
    except Exception:  # noqa: BLE001
        _drop_docker_client()
        client = _docker_client(docker)
        try:
            client.ping()
        except DockerException as exc:
            return _unavailable(specs, _docker_error(exc))
        except Exception as exc:  # noqa: BLE001
            return _unavailable(specs, _docker_error(exc))
    workers = max(1, min(4, len(specs) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        cards = list(pool.map(lambda spec: _inspect(client, spec, settings.log_lines, NotFound), specs))
    return {"available": True, "error": None, "containers": cards}


def _unavailable(specs: list[dict], error: str) -> dict:
    return {
        "available": False,
        "error": error,
        "containers": [_blank(spec, "unknown", error) for spec in specs],
    }


def _docker_error(exc: BaseException) -> str:
    text = short_error(exc).lower()
    if "permission denied" in text or "operation not permitted" in text:
        return "Docker socket is not readable. Run the container as root or in the docker group."
    if "no such file" in text or "connection refused" in text or "connection aborted" in text:
        return "Docker socket is not available, so container status is unknown."
    return "Docker is not available: " + short_error(exc)


def _blank(spec: dict, status: str, detail: str) -> dict:
    return {
        "id": spec["id"],
        "role": spec["role"],
        "title": role_title(spec["id"]),
        "name": spec.get("name") or "",
        "status": status,
        "status_label": "unknown" if status == "unknown" else status,
        "level": UNKNOWN if status == "unknown" else container_level(status),
        "running": False,
        "restart_count": None,
        "uptime_label": "—",
        "cpu_percent": None,
        "memory_used": None,
        "memory_percent": None,
        "memory_label": None,
        "image": None,
        "health": None,
        "oom_killed": False,
        "error_lines": 0,
        "warn_lines": 0,
        "logs": [],
        "log_note": None,
        "detail": detail,
    }


def _inspect(client, spec: dict, log_lines: int, not_found: type[BaseException]) -> dict:
    name = spec.get("name") or ""
    if not name:
        card = _blank(spec, "unknown", "No container name configured")
        card["status_label"] = "not set"
        return card
    try:
        container = client.containers.get(name)
    except not_found:
        card = _blank(spec, "missing", f"No container named {name}")
        card["status_label"] = "missing"
        card["level"] = container_level("missing")
        return card
    except Exception as exc:  # noqa: BLE001
        card = _blank(spec, "unknown", short_error(exc))
        return card
    try:
        return _describe(container, spec, log_lines)
    except Exception as exc:  # noqa: BLE001
        card = _blank(spec, "unknown", short_error(exc))
        card["name"] = name
        return card


def _describe(container, spec: dict, log_lines: int) -> dict:
    attrs = container.attrs or {}
    state = attrs.get("State") or {}
    status = str(state.get("Status") or "unknown")
    health = ((state.get("Health") or {}).get("Status")) if isinstance(state.get("Health"), dict) else None
    restarts = attrs.get("RestartCount")
    try:
        restarts = int(restarts) if restarts is not None else None
    except (TypeError, ValueError):
        restarts = None
    exit_code = state.get("ExitCode")
    oom = bool(state.get("OOMKilled"))
    now = datetime.now(timezone.utc)
    started = parse_docker_time(state.get("StartedAt"))
    finished = parse_docker_time(state.get("FinishedAt"))
    if status == "running" and started is not None:
        uptime = format_uptime((now - started).total_seconds())
    elif status in {"exited", "dead"} and finished is not None:
        uptime = "exited " + format_uptime((now - finished).total_seconds()) + " ago"
    else:
        uptime = "—"
    if status == "exited" and exit_code is not None:
        status_label = f"exited ({exit_code})"
    elif status == "running":
        status_label = "running"
    else:
        status_label = status
    detail = None
    if oom:
        detail = "OOM killed"
    elif health == "unhealthy":
        detail = "Health check failing"

    cpu_pct = None
    mem_used = None
    mem_pct = None
    if status == "running":
        try:
            raw = container.stats(stream=False)
            cpu_pct = cpu_percent_from_stats(raw)
            mem_used, mem_pct = memory_from_stats(raw)
        except Exception:  # noqa: BLE001
            cpu_pct = None

    logs, error_lines, warn_lines, log_note = _logs(container, log_lines)
    image = ((attrs.get("Config") or {}).get("Image")) or getattr(container, "image", None)
    if not isinstance(image, str):
        image = None
    level = container_level(status, restarts, health if isinstance(health, str) else None)
    memory_label = format_bytes(mem_used)
    if memory_label and mem_pct is not None:
        memory_label = f"{memory_label} · {mem_pct:.0f}%"
    return {
        "id": spec["id"],
        "role": spec["role"],
        "title": role_title(spec["id"]),
        "name": spec["name"],
        "status": status,
        "status_label": status_label,
        "level": level,
        "running": status == "running",
        "restart_count": restarts,
        "uptime_label": uptime,
        "cpu_percent": cpu_pct,
        "memory_used": mem_used,
        "memory_percent": mem_pct,
        "memory_label": memory_label,
        "image": image,
        "health": health,
        "oom_killed": oom,
        "error_lines": error_lines,
        "warn_lines": warn_lines,
        "logs": logs,
        "log_note": log_note,
        "detail": detail,
    }


def _logs(container, log_lines: int) -> tuple[list[dict], int, int, str | None]:
    try:
        raw = container.logs(tail=log_lines, timestamps=False)
    except Exception:  # noqa: BLE001
        return [], 0, 0, None
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", "replace")
    else:
        text = str(raw or "")
    lines = [_ANSI.sub("", line).rstrip() for line in text.splitlines() if line.strip()]
    lines = lines[-log_lines:]
    kept, note = filter_log_lines(lines)
    classified = [{"text": line, "level": classify_line(line)} for line in kept]
    errors = sum(1 for line in classified if line["level"] == "error")
    warns = sum(1 for line in classified if line["level"] == "warn")
    return classified, errors, warns, note
