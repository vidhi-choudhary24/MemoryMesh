"""Calls the Google Gemini API.

Uses a plain HTTPS request (the 'requests' library) instead of an SDK, so there is
one less package to install and you can see exactly what is sent.

Every answer is cached in the database. The same prompt never costs a second
API call, and demo replays give exactly the same results.
"""
import hashlib
import json
import time

import requests

from . import config
from .db import now_iso

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Retry policy: the app waits while the AI answers, so keep the worst case short.
CONNECT_TIMEOUT, READ_TIMEOUT = 5, 20        # seconds per attempt
MAX_RETRIES = 1                              # at most 2 attempts in all, whatever a caller asks for
RETRY_WAIT = 2                               # seconds before the one retry; never after the last attempt
TRANSIENT_STATUS = (429, 500, 502, 503, 504)  # rate limit or temporary server problem: worth one retry
ERROR_DETAIL_CHARS = 150                     # how much of Google's error message is shown in the app


class LLMError(Exception):
    """Raised when the AI cannot be used. The message is safe to show in the app."""


def _error_detail(response) -> str:
    """Google's own error message (not the raw response body), on one line and at most
    ERROR_DETAIL_CHARS characters. The API key is removed if the reply ever repeats it."""
    try:
        detail = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError, IndexError):
        detail = response.text
    detail = " ".join(str(detail or "").split())
    if config.GEMINI_API_KEY:
        detail = detail.replace(config.GEMINI_API_KEY, "[key hidden]")
    return detail if len(detail) <= ERROR_DETAIL_CHARS else detail[:ERROR_DETAIL_CHARS - 1] + "…"


def _cache_key(prompt: str, as_json: bool) -> str:
    raw = f"{config.GEMINI_MODEL}|{as_json}|{prompt}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_configured() -> bool:
    return bool(config.GEMINI_API_KEY) and not config.GEMINI_API_KEY.startswith("paste-")


def call_gemini(prompt: str, conn=None, as_json: bool = True, retries: int = 1,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)):
    """Send a prompt to Gemini.

    Returns a Python dict/list when as_json=True, otherwise a string.
    Raises LLMError with a clear message if anything goes wrong.
    Network problems, timeouts and HTTP 429/500/502/503/504 are retried `retries` times (at most
    MAX_RETRIES) after RETRY_WAIT seconds. Error messages never contain the API key.
    A reply that arrived but cannot be used (empty, blocked or not JSON) is not retried: at
    temperature 0 the same prompt gives the same reply.
    """
    retries = max(0, min(int(retries), MAX_RETRIES))
    key = _cache_key(prompt, as_json)
    if conn is not None:
        row = conn.execute("SELECT response FROM llm_cache WHERE key = ?", (key,)).fetchone()
        if row:
            return json.loads(row["response"]) if as_json else row["response"]

    if not is_configured():
        raise LLMError("GEMINI_API_KEY is not set. Add it to the .env file (see .env.example).")

    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0},
    }
    if as_json:
        body["generationConfig"]["responseMimeType"] = "application/json"
    headers = {"x-goog-api-key": config.GEMINI_API_KEY, "Content-Type": "application/json"}
    url = API_URL.format(model=config.GEMINI_MODEL)

    last_error = "unknown error"
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(RETRY_WAIT)
        try:
            response = requests.post(url, headers=headers, json=body, timeout=timeout)
        except requests.RequestException as exc:          # includes connection and read timeouts
            last_error = f"network problem: {exc.__class__.__name__}"
            continue

        if response.status_code in TRANSIENT_STATUS:
            last_error = f"Gemini returned HTTP {response.status_code} (busy or rate-limited)"
            continue
        if response.status_code != 200:
            raise LLMError(f"Gemini returned HTTP {response.status_code}: {_error_detail(response)}")

        try:
            text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, ValueError, TypeError):
            raise LLMError("The AI is unavailable (Gemini returned an empty or blocked answer).") from None

        if as_json:
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                raise LLMError("The AI is unavailable (Gemini did not return valid JSON).") from None
        else:
            parsed = str(text).strip()

        if conn is not None:
            with conn:
                conn.execute("INSERT OR REPLACE INTO llm_cache (key, response, created_at) VALUES (?, ?, ?)",
                             (key, json.dumps(parsed) if as_json else parsed, now_iso()))
        return parsed

    raise LLMError(f"The AI is unavailable after {retries + 1} attempts ({last_error}).")
