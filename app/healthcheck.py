"""Container HEALTHCHECK. Exits 0 when the local status page answers."""

from __future__ import annotations

import os
import sys
import urllib.request


def main() -> int:
    host = os.environ.get("BIND_ADDRESS", "0.0.0.0").strip() or "0.0.0.0"
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    port = os.environ.get("PORT", "8080").strip() or "8080"
    url = f"http://{host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return 0 if response.status == 200 else 1
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())
