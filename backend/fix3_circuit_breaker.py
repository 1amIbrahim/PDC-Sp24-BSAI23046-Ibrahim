"""
fix3_circuit_breaker.py — FIXED: Circuit Breaker + asyncio.wait_for() timeout

Fix 3 (Fault Tolerance):
  • Every LLM call is wrapped in asyncio.wait_for(timeout=5) so a hanging
    LLM can never block the event loop for more than 5 seconds.
  • A CircuitBreaker proxy sits in front of every LLM call:
      CLOSED    -> requests pass through; failures are counted.
                  If >= 5 failures occur within 60 s -> trip to OPEN.
      OPEN      -> all requests are rejected immediately with a fallback
                  response ("AI features temporarily unavailable").
                  After 30 s cooldown -> transition to HALF_OPEN.
      HALF_OPEN -> one probe request is allowed through.
                  Success  -> reset to CLOSED.
                  Failure  -> back to OPEN.

Run:  uvicorn fix3_circuit_breaker:app --port 8001 --reload
"""

import asyncio
import time
from enum import Enum

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


# ── Circuit Breaker ───────────────────────────────────────────────────────────

class CircuitState(Enum):
    CLOSED    = "CLOSED"
    OPEN      = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """
    Stateful proxy with three states: CLOSED -> OPEN -> HALF_OPEN -> CLOSED.

    Parameters
    ----------
    failure_threshold : int   failures inside the window that trip the breaker
    window_seconds    : int   rolling window for counting failures
    cooldown_seconds  : int   how long to stay OPEN before probing again
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        window_seconds: int = 60,
        cooldown_seconds: int = 30,
    ):
        self.state              = CircuitState.CLOSED
        self.failure_count      = 0
        self.window_start       = time.monotonic()
        self.failure_threshold  = failure_threshold
        self.window_seconds     = window_seconds
        self.cooldown_seconds   = cooldown_seconds
        self._opened_at: float  = 0.0

    # ── internal helpers ──────────────────────────────────────────────────────

    def _reset_window_if_expired(self) -> None:
        if time.monotonic() - self.window_start > self.window_seconds:
            self.failure_count = 0
            self.window_start  = time.monotonic()

    # ── public API ────────────────────────────────────────────────────────────

    def allow_request(self) -> bool:
        """Return True if the request should be forwarded to the LLM."""
        if self.state == CircuitState.CLOSED:
            self._reset_window_if_expired()
            return True

        if self.state == CircuitState.OPEN:
            elapsed = time.monotonic() - self._opened_at
            if elapsed >= self.cooldown_seconds:
                self.state = CircuitState.HALF_OPEN
                print(f"[CB] Cooldown elapsed -> HALF_OPEN (probe allowed)")
                return True
            remaining = self.cooldown_seconds - elapsed
            print(f"[CB] OPEN — rejecting immediately (cooldown: {remaining:.0f}s left)")
            return False

        # HALF_OPEN: allow exactly one probe
        return True

    def record_success(self) -> None:
        if self.state == CircuitState.HALF_OPEN:
            print("[CB] Probe succeeded -> CLOSED")
        self.state         = CircuitState.CLOSED
        self.failure_count = 0
        self.window_start  = time.monotonic()

    def record_failure(self) -> None:
        if self.state == CircuitState.HALF_OPEN:
            self.state      = CircuitState.OPEN
            self._opened_at = time.monotonic()
            print("[CB] Probe failed -> OPEN")
            return

        self._reset_window_if_expired()
        self.failure_count += 1
        print(
            f"[CB] Failure recorded "
            f"({self.failure_count}/{self.failure_threshold} in window)"
        )
        if self.failure_count >= self.failure_threshold:
            self.state      = CircuitState.OPEN
            self._opened_at = time.monotonic()
            print("[CB] Threshold reached -> OPEN")

    @property
    def status(self) -> dict:
        return {
            "state":             self.state.value,
            "failure_count":     self.failure_count,
            "failure_threshold": self.failure_threshold,
            "window_seconds":    self.window_seconds,
            "cooldown_seconds":  self.cooldown_seconds,
        }


# Global singleton — shared across all requests in this process
circuit_breaker = CircuitBreaker(
    failure_threshold=5,
    window_seconds=60,
    cooldown_seconds=30,
)

# ── Fallback response (returned when circuit is OPEN or times out) ────────────

FALLBACK_CHALLENGE = {
    "title": "AI features temporarily unavailable",
    "options": [
        "my_list.append(5)",
        "my_list.add(5)",
        "my_list.push(5)",
        "my_list.insert(5)",
    ],
    "correct_answer_id": 0,
    "explanation": (
        "Fallback (cached): In Python, append() is the correct method "
        "to add an element to the end of a list."
    ),
    "_fallback": True,
}


# ── Simulated LLM (still slow / down) ────────────────────────────────────────

async def call_llm_async(difficulty: str) -> dict:
    """
    Async simulation of a hung LLM endpoint.
    In production this would be: await async_openai_client.chat.completions.create(...)
    asyncio.sleep() is used here so asyncio.wait_for() can actually cancel it.
    """
    print(f"[LLM] Sending request for '{difficulty}' challenge...")
    await asyncio.sleep(60)     # simulates a 60-second LLM hang
    return {
        "title": "Unreachable",
        "options": [],
        "correct_answer_id": 0,
        "explanation": "",
    }


# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(title="StudySync — FIXED (Circuit Breaker + Timeout)")


class StudentIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Student-ID"] = "BSAI23046"
        return response


app.add_middleware(StudentIDMiddleware)


@app.post("/api/generate-challenge")
async def generate_challenge(request: Request):
    body       = await request.json()
    difficulty = body.get("difficulty", "easy")

    # ── Gate 1: Circuit Breaker check ────────────────────────────────────────
    if not circuit_breaker.allow_request():
        return JSONResponse(
            status_code=503,
            content={
                "challenge":      FALLBACK_CHALLENGE,
                "circuit_state":  circuit_breaker.state.value,
                "message":        "Circuit OPEN — LLM requests suspended until cooldown.",
            },
        )

    # ── Gate 2: Hard 5-second timeout ────────────────────────────────────────
    try:
        challenge = await asyncio.wait_for(
            call_llm_async(difficulty),
            timeout=5.0,        # LLM must respond within 5 seconds
        )
        circuit_breaker.record_success()
        return JSONResponse(
            status_code=200,
            content={
                "challenge":     challenge,
                "circuit_state": circuit_breaker.state.value,
            },
        )

    except asyncio.TimeoutError:
        circuit_breaker.record_failure()
        print(f"[CB] LLM timed out — returning fallback. State: {circuit_breaker.state.value}")
        return JSONResponse(
            status_code=503,
            content={
                "challenge":     FALLBACK_CHALLENGE,
                "circuit_state": circuit_breaker.state.value,
                "message":       "LLM timeout — fallback response served.",
            },
        )

    except Exception as exc:
        circuit_breaker.record_failure()
        return JSONResponse(
            status_code=503,
            content={
                "challenge":     FALLBACK_CHALLENGE,
                "circuit_state": circuit_breaker.state.value,
                "message":       f"LLM error: {exc}",
            },
        )


@app.get("/health")
async def health():
    # Always responds instantly — even when LLM is down
    return {"status": "ok", **circuit_breaker.status}


@app.get("/circuit-status")
async def circuit_status():
    return circuit_breaker.status
