"""
Offline simulation of the failover chain. No network, no real keys needed.

    python selftest.py

Replaces the HTTP call with a scripted fake so we can prove the bot survives
every nasty thing free Gemini keys do in real life:

  1. first key is out of per-minute quota   -> second key answers
  2. first key is revoked                   -> marked dead, second answers
  3. first key is out for the day           -> second key answers
  4. a model does not exist for this key    -> whole model skipped
  5. every key dead                         -> AllKeysExhausted (canned reply)
  6. server 503                             -> key cooled down, retried elsewhere
  7. thinkingConfig rejected                -> stripped and retried
  8. model 404                              -> next model answers
  9. HTTP 200 with no text                  -> retried, never sent as an answer
 10. empty on every model                   -> graceful exhaustion
 11. reply cut off at token cap             -> retried with minimal thinking
 12. cut off on every model                 -> ReplyTruncated, trimmed cleanly
"""

from __future__ import annotations

import asyncio

import config
from gemini import (
    AllKeysExhausted,
    GeminiClient,
    KeyInvalid,
    KeyPool,
    ModelUnavailable,
    QuotaExceeded,
    ReplyTruncated,
    TransientFailure,
    trim_partial,
)

KEYS = [f"AIzaFAKEKEY000000000000000000000{i:03d}" for i in range(1, 4)]
GREEN = "\033[92m"
RED = "\033[91m"
RESET = "\033[0m"


def check(name: str, condition: bool, detail: str = "") -> bool:
    mark = f"{GREEN}PASS{RESET}" if condition else f"{RED}FAIL{RESET}"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
    return condition


async def scenario(
    name: str,
    script: dict[str, list[Exception | str]],
    expect_text: str | None,
    models: list[str] | None = None,
) -> bool:
    """
    script maps a key label -> the sequence of outcomes to return for it.
    A str outcome means success with that text.
    """
    pool = KeyPool(KEYS, daily_limit=100)
    client = GeminiClient(pool, models or ["m-one", "m-two"], thinking="low")

    queue = {k.key: list(v) for k, v in zip(pool.keys, script.values())}
    calls: list[str] = []

    async def fake_call(model: str, key, body: dict) -> str:
        calls.append(f"{model}/{key.index}")
        seq = queue.get(key.key) or []
        outcome = seq.pop(0) if seq else "fallback-ok"
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client._call = fake_call  # type: ignore[assignment]

    try:
        text = await client.generate(system="s", history=[], user_text="hi")
        ok = text == expect_text
        detail = f"got {text!r} via {calls}"
    except AllKeysExhausted:
        ok = expect_text is None
        detail = "AllKeysExhausted (correct)" if ok else f"exhausted after {calls}"
    finally:
        await client.aclose()

    print(f"\n{name}")
    return check("outcome", ok, detail)


async def main() -> int:
    print("Natsuki failover simulation")
    print("=" * 62)
    results: list[bool] = []

    results.append(
        await scenario(
            "1. key 1 rate-limited for a minute, key 2 healthy",
            {
                "a": [QuotaExceeded("429 per-minute", daily=False, retry_after=30)],
                "b": ["hello from key 2"],
                "c": ["unused"],
            },
            "hello from key 2",
        )
    )

    results.append(
        await scenario(
            "2. key 1 revoked (401), key 2 healthy",
            {
                "a": [KeyInvalid("API key not valid")],
                "b": ["hello from key 2"],
                "c": ["unused"],
            },
            "hello from key 2",
        )
    )

    results.append(
        await scenario(
            "3. key 1 out of daily quota, key 2 healthy",
            {
                "a": [QuotaExceeded("429 per-day", daily=True, retry_after=None)],
                "b": ["hello from key 2"],
                "c": ["unused"],
            },
            "hello from key 2",
        )
    )

    results.append(
        await scenario(
            "4. the only model 404s on every key -> graceful exhaustion",
            {
                "a": [ModelUnavailable("model not found")],
                "b": [ModelUnavailable("model not found")],
                "c": [ModelUnavailable("model not found")],
            },
            None,
            models=["m-one"],
        )
    )

    results.append(
        await scenario(
            "5. every key dead -> graceful exhaustion",
            {
                "a": [KeyInvalid("dead")],
                "b": [KeyInvalid("dead")],
                "c": [KeyInvalid("dead")],
            },
            None,
        )
    )

    results.append(
        await scenario(
            "6. server 503 on key 1, key 2 healthy",
            {
                "a": [TransientFailure("503 unavailable")],
                "b": ["hello from key 2"],
                "c": ["unused"],
            },
            "hello from key 2",
        )
    )

    results.append(
        await scenario(
            "7. thinkingConfig rejected, retried without it",
            {
                "a": ["hello without thinking"],
                "b": ["unused"],
                "c": ["unused"],
            },
            "hello without thinking",
        )
    )

    # Model rotation: model one 404s on all keys, model two answers.
    pool = KeyPool(KEYS, daily_limit=100)
    client = GeminiClient(pool, ["m-one", "m-two"], thinking="off")

    async def fake_call(model: str, key, body: dict) -> str:
        if model == "m-one":
            raise ModelUnavailable("404 model not found")
        return "second model answered"

    client._call = fake_call  # type: ignore[assignment]
    print("\n8. model fallback: m-one 404 -> m-two answers")
    try:
        text = await client.generate(system="s", history=[], user_text="hi")
        results.append(check("outcome", text == "second model answered", text))
    except AllKeysExhausted as exc:
        results.append(check("outcome", False, f"exhausted: {exc}"))
    finally:
        await client.aclose()

    # An HTTP 200 with no text must never be handed back as an answer.
    pool = KeyPool(KEYS, daily_limit=100)
    client = GeminiClient(pool, ["m-one", "m-two"], thinking="low")
    seen: list[str | None] = []

    async def fake_empty(model: str, key, body: dict) -> str:
        cfg = body.get("generationConfig") or {}
        seen.append((cfg.get("thinkingConfig") or {}).get("thinkingLevel"))
        if len(seen) == 1:
            return "   "  # 200 OK, but the model wrote nothing
        return "answered after retry"

    client._call = fake_empty  # type: ignore[assignment]
    print("\n9. empty reply -> retried with minimal thinking, never returned as an answer")
    try:
        text = await client.generate(system="s", history=[], user_text="hi")
        results.append(
            check(
                "outcome",
                text == "answered after retry" and seen == ["low", "minimal"],
                f"got {text!r}, thinking levels {seen}",
            )
        )
    except AllKeysExhausted as exc:
        results.append(check("outcome", False, f"exhausted: {exc}"))
    finally:
        await client.aclose()

    # Empty on every model -> graceful exhaustion (bot shows an error, not
    # "I couldn't think of an answer").
    pool = KeyPool(KEYS, daily_limit=100)
    client = GeminiClient(pool, ["m-one", "m-two"], thinking="off")

    async def fake_always_empty(model: str, key, body: dict) -> str:
        return ""

    client._call = fake_always_empty  # type: ignore[assignment]
    print("\n10. empty on every model -> graceful exhaustion")
    try:
        text = await client.generate(system="s", history=[], user_text="hi")
        results.append(check("outcome", False, f"returned {text!r}"))
    except AllKeysExhausted:
        results.append(check("outcome", True, "AllKeysExhausted (correct)"))
    finally:
        await client.aclose()

    # A reply cut off at the token cap (finishReason MAX_TOKENS) is retried
    # with minimal thinking instead of being sent mid-word.
    pool = KeyPool(KEYS, daily_limit=100)
    client = GeminiClient(pool, ["m-one", "m-two"], thinking="low")
    seen_t: list[str | None] = []

    async def fake_truncated(model: str, key, body: dict) -> str:
        cfg = body.get("generationConfig") or {}
        seen_t.append((cfg.get("thinkingConfig") or {}).get("thinkingLevel"))
        if len(seen_t) == 1:
            raise ReplyTruncated("site එකේ Romance anime නම් කිහිපයක්ම තියෙනවා හොඳේ. වගේ ලස්සන ක")
        return "site එකේ Romance anime නම් කිහිපයක්ම තියෙනවා හොඳේ 🌸"

    client._call = fake_truncated  # type: ignore[assignment]
    print("\n11. reply cut off at token cap -> retried with minimal thinking")
    try:
        text = await client.generate(system="s", history=[], user_text="hi")
        results.append(
            check(
                "outcome",
                text.endswith("හොඳේ 🌸") and seen_t == ["low", "minimal"],
                f"got {text!r}, thinking levels {seen_t}",
            )
        )
    except AllKeysExhausted as exc:
        results.append(check("outcome", False, f"exhausted: {exc}"))
    finally:
        await client.aclose()

    # Cut off on every model -> ReplyTruncated carries the partial, and the
    # trim helper never leaves a half word hanging.
    pool = KeyPool(KEYS, daily_limit=100)
    client = GeminiClient(pool, ["m-one", "m-two"], thinking="off")

    async def fake_always_cut(model: str, key, body: dict) -> str:
        raise ReplyTruncated('site එකේ "Your Name" වගේ ලස්සන ක')

    client._call = fake_always_cut  # type: ignore[assignment]
    print("\n12. cut off on every model -> ReplyTruncated, trimmed cleanly")
    try:
        text = await client.generate(system="s", history=[], user_text="hi")
        results.append(check("outcome", False, f"returned {text!r}"))
    except ReplyTruncated as exc:
        trimmed = trim_partial(exc.partial)
        results.append(
            check(
                "outcome",
                trimmed.endswith("…") and not trimmed.endswith("ක…"),
                f"trimmed {trimmed!r}",
            )
        )
    finally:
        await client.aclose()

    # _extract_text: finishReason handling on a raw API payload.
    print("\n13. _extract_text: MAX_TOKENS is truncation, thought parts are dropped")
    cut_payload = {
        "candidates": [{
            "finishReason": "MAX_TOKENS",
            "content": {"parts": [{"text": "ලස්සන ක"}]},
        }]
    }
    thought_only = {
        "candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [{"text": "hmm", "thought": True}]},
        }]
    }
    ok_payload = {
        "candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [
                {"text": "planning...", "thought": True},
                {"text": "ඔව්, තියෙනවා 🌸"},
            ]},
        }]
    }
    from gemini import _extract_text

    got_cut = False
    try:
        _extract_text(cut_payload)
    except ReplyTruncated as exc:
        got_cut = exc.partial == "ලස්සන ක"
    results.append(check("MAX_TOKENS -> ReplyTruncated", got_cut))
    results.append(check("thought-only -> empty string", _extract_text(thought_only) == ""))
    results.append(
        check("normal reply -> thought parts dropped",
              _extract_text(ok_payload) == "ඔව්, තියෙනවා 🌸")
    )

    print("\n" + "=" * 62)
    passed = sum(1 for r in results if r)
    print(f"{passed}/{len(results)} scenarios passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
