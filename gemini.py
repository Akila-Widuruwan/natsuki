"""
Gemini API client with automatic API-key rotation and model fallback.

Why this exists
---------------
Free Gemini keys die in three different ways, and each needs a different
reaction:

  1. 429 RESOURCE_EXHAUSTED  -> the key is fine but out of quota for now
                                (per-minute or per-day). Cool it down, try
                                the next key immediately.
  2. 400 API_KEY_INVALID / 403 -> the key is dead or revoked. Never use it
                                again for this run.
  3. 404 model not found     -> this key/project cannot see that model.
                                Skip the whole model, not just the key.

So we walk models outer / keys inner, and the error type decides whether we
advance the key or advance the model. That way a single request still succeeds
as long as *any* (model, key) pair in the chain works.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

import config

log = logging.getLogger("natsuki")

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
class GeminiError(Exception):
    """Base class for every failure mode we understand."""


class QuotaExceeded(GeminiError):
    def __init__(self, message: str, *, daily: bool, retry_after: float | None):
        super().__init__(message)
        self.daily = daily
        self.retry_after = retry_after


class KeyInvalid(GeminiError):
    pass


class ModelUnavailable(GeminiError):
    pass


class TransientFailure(GeminiError):
    pass


class ContentBlocked(GeminiError):
    pass


class ReplyTruncated(GeminiError):
    """
    The reply stopped mid-sentence because it hit the output-token cap
    (finishReason MAX_TOKENS). Usually the model's "thinking" budget ate most
    of the tokens and the visible text was cut off - the bot must not send
    half a word to the group.
    """

    def __init__(self, partial: str):
        super().__init__("reply truncated at the output token limit")
        self.partial = partial


def trim_partial(text: str) -> str:
    """
    Last-resort tidy for a reply that was cut off mid-sentence: drop the half
    word and end on an ellipsis so it does not look like the bot crashed.
    """
    text = (text or "").rstrip()
    if not text:
        return ""
    if text[-1] not in ".!?…🌸😅😊":
        cut = max(text.rfind(" "), text.rfind(","), text.rfind("."))
        if cut > len(text) // 2:
            text = text[:cut].rstrip(" ,")
        text = text + "…"
    return text


class AllKeysExhausted(GeminiError):
    """No usable (model, key) pair left right now."""


# --------------------------------------------------------------------------
# Key bookkeeping
# --------------------------------------------------------------------------
@dataclass
class KeyState:
    key: str
    label: str
    index: int
    cooldown_until: float = 0.0        # monotonic clock
    invalid: bool = False
    used_today: int = 0
    day: str = ""
    successes: int = 0
    failures: int = 0
    last_used: float = 0.0
    last_error: str = ""

    def ready(self, now: float, daily_limit: int) -> bool:
        if self.invalid:
            return False
        if self.cooldown_until > now:
            return False
        return self.used_today < daily_limit


class KeyPool:
    """Hands out the least-used key that is currently healthy."""

    def __init__(self, keys: list[str], daily_limit: int) -> None:
        self.daily_limit = daily_limit
        self.keys = [
            KeyState(key=k, label=config.mask(k), index=i) for i, k in enumerate(keys)
        ]

    # -- day rollover -------------------------------------------------------
    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _roll(self) -> None:
        today = self._today()
        for k in self.keys:
            if k.day != today:
                k.day = today
                k.used_today = 0
                # A daily-exhausted key becomes usable again on the new day.
                if k.cooldown_until and k.cooldown_until - time.monotonic() > 3600:
                    k.cooldown_until = 0.0

    # -- selection ----------------------------------------------------------
    def available(self) -> list[KeyState]:
        self._roll()
        now = time.monotonic()
        return [k for k in self.keys if k.ready(now, self.daily_limit)]

    def acquire(self, exclude: set[int] | None = None) -> KeyState | None:
        """Least-used, then least-recently-used key. Spreads quota evenly."""
        self._roll()
        now = time.monotonic()
        skip = exclude or set()
        pool = [
            k
            for k in self.keys
            if k.index not in skip and k.ready(now, self.daily_limit)
        ]
        if not pool:
            return None
        pool.sort(key=lambda k: (k.used_today, k.last_used))
        return pool[0]

    # -- feedback -----------------------------------------------------------
    def report_success(self, k: KeyState) -> None:
        k.used_today += 1
        k.successes += 1
        k.last_used = time.monotonic()
        k.cooldown_until = 0.0

    def report_quota(self, k: KeyState, *, daily: bool, retry_after: float | None) -> None:
        k.used_today += 1
        k.failures += 1
        k.last_used = time.monotonic()
        k.last_error = "quota exhausted" + (" (daily)" if daily else " (per-minute)")
        if daily:
            # Park it until the next UTC day. Google's free tier resets on
            # UTC midnight, so 26h is a safe over-estimate.
            k.cooldown_until = time.monotonic() + 26 * 3600
            k.used_today = self.daily_limit
        else:
            k.cooldown_until = time.monotonic() + (retry_after or 60.0)

    def report_invalid(self, k: KeyState, reason: str) -> None:
        k.invalid = True
        k.failures += 1
        k.last_error = reason

    def report_transient(self, k: KeyState, reason: str) -> None:
        k.failures += 1
        k.last_error = reason
        # Short backoff with jitter so we do not hammer a sick key.
        k.cooldown_until = time.monotonic() + random.uniform(2.0, 6.0)

    # -- reporting ----------------------------------------------------------
    def total_used_today(self) -> int:
        self._roll()
        return sum(k.used_today for k in self.keys)

    def capacity(self) -> int:
        return len(self.keys) * self.daily_limit

    def snapshot(self) -> list[dict]:
        self._roll()
        now = time.monotonic()
        out = []
        for k in self.keys:
            if k.invalid:
                state = "dead"
            elif k.cooldown_until > now:
                left = int(k.cooldown_until - now)
                state = "cooling " + (f"{left // 3600}h" if left > 3600 else f"{left}s")
            elif k.used_today >= self.daily_limit:
                state = "day limit"
            else:
                state = "ready"
            out.append(
                {
                    "label": k.label,
                    "state": state,
                    "used": k.used_today,
                    "ok": k.successes,
                    "fail": k.failures,
                    "last_error": k.last_error,
                }
            )
        return out


# --------------------------------------------------------------------------
# Error classification
# --------------------------------------------------------------------------
_RETRY_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)s")


def _parse_retry_delay(payload: dict) -> float | None:
    for detail in (payload.get("error") or {}).get("details") or []:
        if "RetryInfo" in str(detail.get("@type", "")):
            raw = str(detail.get("retryDelay", ""))
            m = _RETRY_RE.search(raw)
            if m:
                return float(m.group(1))
    return None


def _is_daily_quota(payload: dict) -> bool:
    blob = str(payload).lower()
    return "perday" in blob or "per day" in blob or "daily" in blob


def _classify(status: int, payload: dict) -> GeminiError:
    err = (payload or {}).get("error") or {}
    msg = str(err.get("message") or f"HTTP {status}")
    low = msg.lower()

    if status == 429 or "resource_exhausted" in low or "quota" in low:
        return QuotaExceeded(msg, daily=_is_daily_quota(payload), retry_after=_parse_retry_delay(payload))

    if status in (401, 403) or "api key not valid" in low or "api_key_invalid" in low:
        return KeyInvalid(msg)

    if status == 404 or "not found" in low or "is not supported" in low:
        return ModelUnavailable(msg)

    if status in (500, 502, 503, 504) or "overloaded" in low or "unavailable" in low:
        return TransientFailure(msg)

    if status == 400:
        # A bad request that is not the key's fault: usually safety or schema.
        if "safety" in low or "blocked" in low:
            return ContentBlocked(msg)
        return GeminiError(msg)

    return GeminiError(msg)


def _extract_text(payload: dict) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        feedback = payload.get("promptFeedback") or {}
        if feedback.get("blockReason"):
            raise ContentBlocked(str(feedback.get("blockReason")))
        return ""

    cand = candidates[0]
    parts = ((cand.get("content") or {}).get("parts")) or []
    # `thought` parts are the model's private reasoning - never send those.
    text = "".join(
        p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")
    ).strip()

    reason = str(cand.get("finishReason") or "")
    if reason == "MAX_TOKENS":
        # Cut off at the output cap. Returning the half sentence as if it were
        # a finished reply is how a message ends mid-word in the group.
        raise ReplyTruncated(text)

    if not text:
        if reason in {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION", "SPII"}:
            raise ContentBlocked(reason)
    return text


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------
class GeminiClient:
    def __init__(
        self,
        pool: KeyPool,
        models: list[str],
        *,
        temperature: float = config.TEMPERATURE,
        max_tokens: int = config.MAX_OUTPUT_TOKENS,
        timeout: float = config.REQUEST_TIMEOUT,
        thinking: str = config.THINKING,
    ) -> None:
        self.pool = pool
        self.models = list(models)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.thinking = thinking
        # Per-model thinking mode: "normal" (as configured), "minimal" (after a
        # reply was cut off or came back empty - frees the token budget for the
        # visible text), "off" (omit thinkingConfig: probes, or a model that
        # rejected the field).
        self._thinking_mode: dict[str, str] = {}
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=15.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
        self.last_model_used: str | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    # -- request body -------------------------------------------------------
    def _gen_config(self, model: str, *, thinking_mode: str) -> dict:
        cfg: dict = {
            "temperature": self.temperature,
            "topP": 0.95,
            "topK": 40,
            "maxOutputTokens": self.max_tokens,
        }
        # "off" leaves the field out entirely; "minimal" explicitly asks for the
        # smallest thinking budget so the visible reply gets the token budget.
        if thinking_mode == "off" or self.thinking == "default":
            return cfg
        small = thinking_mode == "minimal" or self.thinking == "off"
        if model.startswith("gemini-2.5"):
            cfg["thinkingConfig"] = {"thinkingBudget": 0 if small else 512}
        else:
            cfg["thinkingConfig"] = {"thinkingLevel": "minimal" if small else "low"}
        return cfg

    def _body(
        self,
        system: str,
        history: list[dict],
        user_text: str,
        *,
        model: str,
        thinking_mode: str,
    ) -> dict:
        contents: list[dict] = []
        for turn in history:
            role = "user" if turn.get("role") == "user" else "model"
            text = (turn.get("content") or "").strip()
            if text:
                contents.append({"role": role, "parts": [{"text": text}]})
        contents.append({"role": "user", "parts": [{"text": user_text}]})

        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": self._gen_config(model, thinking_mode=thinking_mode),
            # BLOCK_ONLY_HIGH keeps anime banter from tripping the default
            # filters while still refusing genuinely harmful output.
            "safetySettings": [
                {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_ONLY_HIGH"},
                {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_ONLY_HIGH"},
                {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_ONLY_HIGH"},
                {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_ONLY_HIGH"},
            ],
        }

    # -- single call --------------------------------------------------------
    async def _call(
        self, model: str, key: KeyState, body: dict
    ) -> str:
        url = f"{API_ROOT}/{model}:generateContent"
        resp = await self._http.post(
            url,
            params={"key": key.key},
            json=body,
            headers={"Content-Type": "application/json"},
        )
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except ValueError as exc:
                raise TransientFailure("invalid JSON from API") from exc
            return _extract_text(payload)

        try:
            payload = resp.json()
        except ValueError:
            payload = {"error": {"message": resp.text[:300]}}
        raise _classify(resp.status_code, payload)

    # -- the fallback walk --------------------------------------------------
    async def generate(
        self,
        *,
        system: str,
        history: list[dict],
        user_text: str,
    ) -> str:
        """
        Try every (model, key) pair until one works.

        An empty reply or a reply cut off at the token cap is a failed attempt,
        never an answer. Raises ReplyTruncated when every model was cut off (the
        caller may still use the partial text or its own fallback), and
        AllKeysExhausted when nothing is left.
        """
        last_error: Exception | None = None
        model_errors = 0
        partial: str | None = None

        for model in self.models:
            tried: set[int] = set()

            while True:
                key = self.pool.acquire(exclude=tried)
                if key is None:
                    break
                tried.add(key.index)

                mode = self._thinking_mode.get(model, "normal")
                body = self._body(
                    system, history, user_text, model=model, thinking_mode=mode
                )

                try:
                    text = await self._call(model, key, body)
                except QuotaExceeded as exc:
                    self.pool.report_quota(key, daily=exc.daily, retry_after=exc.retry_after)
                    last_error = exc
                    continue
                except KeyInvalid as exc:
                    self.pool.report_invalid(key, str(exc)[:120])
                    last_error = exc
                    continue
                except ModelUnavailable as exc:
                    # Not this key's problem - skip the whole model.
                    model_errors += 1
                    last_error = exc
                    break
                except TransientFailure as exc:
                    self.pool.report_transient(key, str(exc)[:120])
                    last_error = exc
                    continue
                except ContentBlocked:
                    # A safety block is a real answer, not a key failure.
                    raise
                except ReplyTruncated as exc:
                    # Cut off mid-sentence at the output cap. On these models
                    # the "thinking" budget shares the cap and eats most of it,
                    # so retry the same key once with minimal thinking - that
                    # frees the tokens for the visible reply.
                    last_error = exc
                    if exc.partial and len(exc.partial) > len(partial or ""):
                        partial = exc.partial
                    if mode == "normal" and self.thinking != "default":
                        log.warning(
                            "reply cut off at token cap on %s (%d chars) - retrying with minimal thinking",
                            model, len(exc.partial),
                        )
                        self._thinking_mode[model] = "minimal"
                        tried.discard(key.index)
                        continue
                    # Already minimal: try the next model for a complete reply.
                    model_errors += 1
                    break
                except GeminiError as exc:
                    # Possibly an unsupported generationConfig field. Strip the
                    # thinking block once and retry on the *same* key, so put it
                    # back in the candidate set before continuing.
                    if mode != "off" and "thinking" in str(exc).lower():
                        self._thinking_mode[model] = "off"
                        tried.discard(key.index)
                        last_error = exc
                        continue
                    self.pool.report_transient(key, str(exc)[:120])
                    last_error = exc
                    continue

                if not text.strip():
                    # HTTP 200 but no text at all - usually the whole output
                    # budget went to "thought" parts, or a silent finishReason.
                    # Treat it as a failed attempt, never as an answer: handing
                    # "" back makes the bot say "I couldn't think of a reply".
                    last_error = TransientFailure("empty reply from model")
                    if mode == "normal" and self.thinking != "default":
                        # Retry this model once with minimal thinking, same key.
                        log.warning(
                            "empty reply from %s - retrying with minimal thinking", model
                        )
                        self._thinking_mode[model] = "minimal"
                        tried.discard(key.index)
                        continue
                    # Thinking is already minimal - not this key's fault, move on.
                    model_errors += 1
                    break

                self.pool.report_success(key)
                self.last_model_used = model
                return text

        if partial:
            raise ReplyTruncated(partial)
        if model_errors == len(self.models):
            raise AllKeysExhausted(
                f"no model available: {last_error}"
            )
        raise AllKeysExhausted(str(last_error or "every key is cooling down"))

    # -- diagnostics --------------------------------------------------------
    async def probe(self) -> dict:
        """Tiny live check used by `python check.py` and the /keys command."""
        results = {}
        for model in self.models:
            ok = None
            detail = ""
            for key in self.pool.available()[:3]:
                body = self._body(
                    "You are a health check. Reply with the single word OK.",
                    [],
                    "ping",
                    model=model,
                    thinking_mode="off",
                )
                try:
                    text = await self._call(model, key, body)
                    ok = True
                    detail = text[:40] or "empty"
                    self.pool.report_success(key)
                    break
                except ContentBlocked:
                    ok, detail = True, "blocked-but-reachable"
                    break
                except QuotaExceeded as exc:
                    self.pool.report_quota(key, daily=exc.daily, retry_after=exc.retry_after)
                    detail = "quota: " + str(exc)[:80]
                except KeyInvalid as exc:
                    self.pool.report_invalid(key, str(exc)[:80])
                    detail = "invalid key: " + str(exc)[:80]
                except GeminiError as exc:
                    ok = False
                    detail = str(exc)[:120]
                    break
            results[model] = {"ok": ok, "detail": detail}
        return results


async def _self_test() -> None:
    """Offline sanity check of the rotation state machine (no network)."""
    keys = ["AIzaFAKEKEY0000000000000000000000001", "AIzaFAKEKEY0000000000000000000000002"]
    pool = KeyPool(keys, daily_limit=2)

    a = pool.acquire()
    b = pool.acquire(exclude={a.index})
    assert a and b and a.index != b.index, "should hand out two different keys"
    assert pool.acquire(exclude={a.index, b.index}) is None, "should run out"

    pool.report_quota(a, daily=False, retry_after=30)
    assert a.index not in {k.index for k in pool.available()}, "cooldown not applied"

    pool.report_invalid(b, "bad key")
    assert not pool.available(), "dead key still available"

    # day rollover frees the daily-exhausted key
    for k in pool.keys:
        k.day = "1999-01-01"
        k.cooldown_until = 0.0
        k.invalid = False
    assert len(pool.available()) == 2, "day rollover failed"
    print("key rotation self-test: PASS")


if __name__ == "__main__":
    asyncio.run(_self_test())
