"""Minimal Gemini client (REST).

    generate_json(prompt, models, temperature=0.9) -> dict
    generate_text(prompt, models, tools=None, temperature=0.7, rounds=3) -> (text, groundingMetadata)
        tools=[{"google_search": {}}] grounds the answer with Google Search (free tier); no JSON mime type then.
"""
import json
import os
import time

import requests

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

BUSY_WAITS = (10, 30)  # waits after a 500/503 before retrying the same model (then the next model)
ROUND_WAITS = (60, 180)  # waits before the second and third rounds when every model failed

# Models that returned 404 this run (retired / not available to this key) are skipped next time.
_unavailable: set[str] = set()
# (model, grounded) pairs whose daily quota is used up this run: not asked again (a grounded call has its own quota)
_exhausted: set[tuple[str, bool]] = set()


def generate_json(prompt: str, models, temperature: float = 0.9, retries: int = 4) -> dict:
    """models: a model name or a list tried in order.

    404 (retired) → skip that model for the rest of the run.
    500/503 (overloaded) → retried after BUSY_WAITS, then the next model.
    429 per-minute rate limit → wait (retryDelay, at most 60 s) and retry the same model, up to 3 tries.
    429 daily / missing quota (no per-minute quota id) → the next model at once.
    If every model fails, wait (ROUND_WAITS) and go round the list again, up to `rounds` times.
    """
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    if isinstance(models, str):
        models = [models]

    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }
    return _run(models, key, body, retries, _parse_json, 3)


def generate_text(prompt: str, models, tools=None, temperature: float = 0.7, retries: int = 4,
                  rounds: int = 3) -> tuple[str, dict]:
    """Plain text + the candidate's groundingMetadata ({} when not grounded). Same retry / fallback rules as
    generate_json; `rounds=1` skips the waits and later rounds (e.g. a grounded call that has a fallback)."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    if isinstance(models, str):
        models = [models]
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature}}
    if tools:
        body["tools"] = tools
    return _run(models, key, body, retries, _parse_text, rounds)


def _run(models, key, body, retries, parse, rounds):
    errors = []
    grounded = bool(body.get("tools"))
    usable = lambda: [m for m in models if m not in _unavailable and (m, grounded) not in _exhausted]
    for round_no in range(rounds):
        if not usable():
            break  # every model is retired or out of quota: waiting won't help
        if round_no:
            wait = ROUND_WAITS[min(round_no, len(ROUND_WAITS)) - 1]
            print(f"All Gemini models busy, waiting {wait}s before one more round", flush=True)
            time.sleep(wait)
        for model in usable():
            result, error = _try_model(model, key, body, retries, parse)
            if result is not None:
                return result
            if error == "daily quota used up":
                _exhausted.add((model, grounded))
            errors.append(f"{model}: {error}")
    raise RuntimeError("All Gemini models failed — " + " | ".join(errors[-6:] or ["no models left to try"]))


def _parse_json(text: str, cand: dict):
    try:
        return json.loads(_strip_fences(text))
    except json.JSONDecodeError:
        raise ValueError(f"invalid JSON: {text[:200]}")


def _parse_text(text: str, cand: dict):
    if not text.strip():
        raise ValueError("empty text")
    return text, cand.get("groundingMetadata") or {}


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}]   gemini: {msg}", flush=True)


def _try_model(model: str, key: str, body: dict, retries: int, parse=_parse_json):
    last_error = ""
    for attempt in range(retries):
        started = time.time()
        _log(f"asking {model} (attempt {attempt + 1})")
        try:
            r = requests.post(
                API.format(model=model),
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                json=body,
                timeout=(15, 120),  # connect, read
            )
        except requests.Timeout:
            _log(f"{model} gave no answer in 2 min, trying the next model")
            return None, "timeout"
        except requests.RequestException as e:
            last_error = f"network: {e}"
            _log(f"network error: {e}")
            time.sleep(10)
            continue
        _log(f"{model} replied {r.status_code} after {time.time() - started:.0f}s")
        if r.status_code == 404:
            _unavailable.add(model)
            print(f"Gemini model '{model}' not available (404), trying the next one", flush=True)
            return None, "404 not found"
        if r.status_code in (500, 502, 503, 504):
            last_error = f"{r.status_code} busy"
            if attempt >= len(BUSY_WAITS):
                print(f"Gemini model '{model}' busy ({r.status_code}), trying the next one", flush=True)
                return None, last_error
            _log(f"{model} busy, waiting {BUSY_WAITS[attempt]}s")
            time.sleep(BUSY_WAITS[attempt])  # 503s on the free tier usually clear within a minute
            continue
        if r.status_code == 429:
            quota_id, delay = quota_info(r.text)
            last_error = f"429 {quota_id or 'rate limit'}: {r.text[:200]}"
            if not per_minute(r.text, quota_id):
                # a daily quota, or a quota this key doesn't have at all (Google Search grounding on the free tier
                # answered 429 to every request in Dec 2026): waiting doesn't help, the next model might
                _log(f"{model} quota used up ({quota_id or 'no quota id'}), trying the next model")
                return None, "daily quota used up"
            if attempt >= 2:
                _log(f"{model} still rate limited, trying the next model")
                return None, last_error
            wait = min(60, delay or 20 * (attempt + 1))
            _log(f"{model} per-minute rate limit ({quota_id or '?'}), waiting {wait:.0f}s")
            time.sleep(wait)
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Gemini error {r.status_code} for {model}: {r.text[:500]}")
        data = r.json()
        try:
            cand = data["candidates"][0]
            parts = cand["content"]["parts"]
        except (KeyError, IndexError):
            last_error = f"empty response: {json.dumps(data)[:200]}"
            time.sleep(5)
            continue
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        try:
            return parse(text, cand), ""
        except ValueError as e:
            last_error = str(e)
            continue
    return None, last_error


def quota_info(body: str) -> tuple[str, float | None]:
    """(quotaId, retryDelay seconds) from a 429 error body; ("", None) when it carries none."""
    try:
        details = json.loads(body).get("error", {}).get("details") or []
    except (ValueError, AttributeError):
        return "", None
    quota_id, delay = "", None
    for d in details:
        for v in d.get("violations") or []:
            quota_id = quota_id or str(v.get("quotaId") or "")
        rd = d.get("retryDelay")
        if isinstance(rd, str) and rd.endswith("s"):
            try:
                delay = float(rd[:-1])
            except ValueError:
                pass
    return quota_id, delay


def per_minute(body: str, quota_id: str) -> bool:
    """True for a per-minute rate limit (worth a short wait), False for a daily or missing quota."""
    if "PerDay" in quota_id or "PerDay" in body or "per day" in body.lower():
        return False
    if "PerMinute" in quota_id:
        return True
    # no quota id: "exceeded your current quota" without a per-minute id is a quota this key can't use now
    return "exceeded your current quota" not in body.lower()


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    return t.strip()
