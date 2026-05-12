"""
test_fix3.py — Demonstrates the before/after of Fix 3 (Circuit Breaker)

BEFORE (broken_fix3.py on port 8000):
  3 concurrent requests are sent. Because the LLM call is a synchronous
  time.sleep(60) inside an async endpoint, the event loop is frozen and
  every request times out after the test's 8-second client timeout.
  The /health endpoint also hangs — the whole server is dead.

AFTER (fix3_circuit_breaker.py on port 8001):
  8 sequential requests are sent.
  • Requests 1–5  hit the LLM, each times out in ~5 s (asyncio.wait_for).
    The circuit breaker increments its failure counter each time.
  * Request 5 trips the breaker -> state becomes OPEN.
  • Requests 6–8  are rejected INSTANTLY (< 0.01 s) with a fallback
    response — the LLM is never contacted again until the cooldown expires.

Usage
-----
  # Terminal 1 — broken server
  uvicorn broken_fix3:app --port 8000

  # Terminal 2 — fixed server
  uvicorn fix3_circuit_breaker:app --port 8001

  # Terminal 3 — run this script
  python test_fix3.py broken        # show the hang
  python test_fix3.py fixed         # show the circuit breaker working
  python test_fix3.py both          # run broken test first, then fixed
"""

import asyncio
import sys
import time

import httpx

BROKEN_URL = "http://localhost:8000"
FIXED_URL  = "http://localhost:8001"


# ── Helpers ───────────────────────────────────────────────────────────────────

def fmt(elapsed: float) -> str:
    return f"{elapsed:.2f}s"


def print_header(title: str) -> None:
    bar = "=" * 60
    print(f"\n{bar}\n  {title}\n{bar}")


# ── BROKEN test ───────────────────────────────────────────────────────────────

async def test_broken() -> None:
    print_header("BROKEN SERVER  (port 8000) — expects hangs / timeouts")

    async with httpx.AsyncClient(base_url=BROKEN_URL, timeout=8.0) as client:

        # 1. Fire 3 concurrent challenge requests
        print("\n[1] Sending 3 concurrent POST /api/generate-challenge …")
        t0 = time.monotonic()
        tasks = [
            client.post("/api/generate-challenge", json={"difficulty": "easy"})
            for _ in range(3)
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        elapsed = time.monotonic() - t0

        for i, r in enumerate(results, 1):
            if isinstance(r, Exception):
                print(f"  Request {i}: TIMEOUT / ERROR after {fmt(elapsed)} — {type(r).__name__}: {r}")
            else:
                print(f"  Request {i}: HTTP {r.status_code} in {fmt(elapsed)}")

        # 2. Check whether /health is also blocked
        print("\n[2] GET /health (should also be blocked) …")
        t0 = time.monotonic()
        try:
            r = await client.get("/health")
            print(f"  /health: HTTP {r.status_code} in {fmt(time.monotonic() - t0)}")
        except Exception as exc:
            print(f"  /health: TIMEOUT after {fmt(time.monotonic() - t0)} — {exc}")

    print(
        "\nConclusion: the entire server was frozen because time.sleep() ran\n"
        "on the event-loop thread, blocking ALL concurrent requests.\n"
    )


# ── FIXED test ────────────────────────────────────────────────────────────────

async def test_fixed() -> None:
    print_header("FIXED SERVER  (port 8001) — expects Circuit Breaker trip")

    async with httpx.AsyncClient(base_url=FIXED_URL, timeout=10.0) as client:

        print(
            "\n[1] Sending 8 sequential POST /api/generate-challenge\n"
            "    (threshold = 5 failures -> circuit trips on request 5)\n"
        )

        for i in range(1, 9):
            t0 = time.monotonic()
            try:
                r       = await client.post("/api/generate-challenge", json={"difficulty": "easy"})
                elapsed = time.monotonic() - t0
                data    = r.json()
                state   = data.get("circuit_state", "?")
                fb      = data.get("challenge", {}).get("_fallback", False)
                msg     = data.get("message", "")
                print(
                    f"  Req {i:>2}: HTTP {r.status_code}  "
                    f"time={fmt(elapsed):>7}  "
                    f"state={state:<10}  "
                    f"fallback={str(fb):<5}  "
                    f"{msg}"
                )
            except Exception as exc:
                elapsed = time.monotonic() - t0
                print(f"  Req {i:>2}: ERROR in {fmt(elapsed)} — {exc}")

        # 2. Verify /health still responds
        print("\n[2] GET /health (must respond instantly even with LLM down) …")
        t0 = time.monotonic()
        r  = await client.get("/health")
        print(f"  /health: HTTP {r.status_code} in {fmt(time.monotonic() - t0)} | {r.json()}")

        # 3. Check X-Student-ID header
        print("\n[3] Verifying X-Student-ID middleware header …")
        r = await client.get("/health")
        sid = r.headers.get("x-student-id", "MISSING")
        passed = "PASS" if sid == "BSAI23046" else "FAIL"
        print(f"  X-Student-ID: {sid}  [{passed}]")

    print(
        "\nConclusion: asyncio.wait_for() cut each LLM call at 5 s.\n"
        "After 5 failures the breaker opened; subsequent requests were\n"
        "rejected in < 10 ms without ever touching the LLM.\n"
        "/health remained responsive throughout.\n"
    )


# ── Entry point ───────────────────────────────────────────────────────────────

async def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "both"

    if mode == "broken":
        await test_broken()
    elif mode == "fixed":
        await test_fixed()
    elif mode == "both":
        await test_broken()
        await test_fixed()
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
