"""Screenshot dashboardu w CI — „wbudowana przeglądarka" GitHub Actions.

Startuje dashboard (uvicorn w wątku) na danych syntetycznych, czeka na
pierwsze świece, robi pełny zrzut ekranu Playwrightem (chromium) i zapisuje
artefakt PNG. Używane przez workflow desk-live.yml.

    python scripts/ci_screenshot.py --out screenshot.png --port 8001
"""

from __future__ import annotations

import argparse
import socket
import threading
import time
from pathlib import Path


def wait_for_state(port: int, timeout_s: float = 40.0) -> None:
    """Czekaj aż /api/state zwróci snapshot z co najmniej 30 świecami."""
    import json
    import urllib.request

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/state", timeout=3
            ) as r:
                data = json.loads(r.read().decode("utf-8"))
            if len(data.get("data", {}).get("bars", [])) >= 30:
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("dashboard nie zaserwował snapshotu na czas")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="screenshot.png")
    p.add_argument("--port", type=int, default=8001)
    p.add_argument("--n-bars", type=int, default=400)
    p.add_argument("--strategy", default="vote")
    args = p.parse_args()

    from quantlab_research.desk.dashboard import run_demo

    t = threading.Thread(
        target=run_demo,
        kwargs=dict(
            port=args.port, n_bars=args.n_bars, interval=0.005, strategy=args.strategy
        ),
        daemon=True,
    )
    t.start()

    # czekaj aż port zacznie nasłuchiwać
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", args.port), timeout=1):
                break
        except OSError:
            time.sleep(0.2)
    else:
        raise RuntimeError("port dashboardu nie wstał")
    wait_for_state(args.port)

    from playwright.sync_api import sync_playwright

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"http://127.0.0.1:{args.port}", wait_until="networkidle")
        page.wait_for_timeout(2500)  # pierwsze snapshotty WS + render canvas
        page.screenshot(path=str(out), full_page=True)
        browser.close()
    print(f"screenshot: {out.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
