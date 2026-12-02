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


class LLMError(Exception):
    """Raised when the AI cannot be used. The message is safe to show in the app."""


def _cache_key(prompt: str, as_json: bool) -> str:
    raw = f"{config.GEMINI_MODEL}|{as_json}|{prompt}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_configured() -> bool:
    return bool(config.GEMINI_API_KEY) and not config.GEMINI_API_KEY.startswith("paste-")


def call_gemini(prompt: str, conn=None, as_json: bool = True, retries: int = 2, timeout: int = 30):
    """Send a prompt to Gemini.

    Returns a Python dict/list when as_json=True, otherwise a string.
    Raises LLMError with a clear message if anything goes wrong.
    """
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
        try:
            response = requests.post(url, headers=headers, json=body, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"network problem: {exc.__class__.__name__}"
            time.sleep(1.5 * (attempt + 1))
            continue

        if response.status_code in (429, 500, 502, 503, 504):
            # Rate limit or temporary server problem: wait and try again
            last_error = f"Gemini returned HTTP {response.status_code} (busy or rate-limited)"
            time.sleep(2 * (attempt + 1))
            continue
        if response.status_code != 200:
            raise LLMError(f"Gemini returned HTTP {response.status_code}: {response.text[:300]}")

        try:
            text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, ValueError):
            last_error = "Gemini returned an empty or blocked answer"
            continue

        if as_json:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                last_error = "Gemini did not return valid JSON"
                continue
        else:
            parsed = text.strip()

        if conn is not None:
            with conn:
                conn.execute("INSERT OR REPLACE INTO llm_cache (key, response, created_at) VALUES (?, ?, ?)",
                             (key, json.dumps(parsed) if as_json else parsed, now_iso()))
        return parsed

    raise LLMError(f"The AI is unavailable after {retries + 1} attempts ({last_error}).")
