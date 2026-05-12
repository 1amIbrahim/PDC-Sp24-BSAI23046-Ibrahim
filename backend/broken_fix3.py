"""
broken_fix3.py — BROKEN: No Circuit Breaker, No Timeout

Problem 3 (Fault Tolerance): The LLM call is synchronous and blocking.
When the LLM hangs, time.sleep() inside an async endpoint runs on the
event loop thread, freezing the ENTIRE server — every other request
(including /health) hangs until the 60-second LLM timeout expires.

Run:  uvicorn broken_fix3:app --port 8000 --reload
"""

import time
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

app = FastAPI(title="StudySync — BROKEN (No Circuit Breaker)")


class StudentIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Student-ID"] = "BSAI23046"
        return response


app.add_middleware(StudentIDMiddleware)


# ── Simulated LLM that is currently down ──────────────────────────────────────
def call_llm_sync(difficulty: str) -> dict:
    """
    Synchronous, BLOCKING call — mimics the real OpenAI SDK client.
    When the LLM is down it just never returns until OS TCP timeout (~60s).
    time.sleep() is used here to reproduce that hang deterministically.
    """
    print(f"[BROKEN] Calling LLM for '{difficulty}'… server will hang for 60 s")
    time.sleep(60)          # <-- blocks the event-loop thread; nothing else can run
    return {
        "title": "Unreachable",
        "options": [],
        "correct_answer_id": 0,
        "explanation": "",
    }


# ── Routes ────────────────────────────────────────────────────────────────────
@app.post("/api/generate-challenge")
async def generate_challenge(request: Request):
    body = await request.json()
    difficulty = body.get("difficulty", "easy")

    # BROKEN: synchronous blocking call inside an async endpoint.
    # FastAPI runs this on the same event-loop thread → entire server freezes.
    challenge = call_llm_sync(difficulty)

    return JSONResponse({"challenge": challenge})


@app.get("/health")
async def health():
    # This endpoint also HANGS while the LLM call above is blocking.
    return {"status": "ok"}
