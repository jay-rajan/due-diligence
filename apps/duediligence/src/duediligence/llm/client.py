"""LLM access, behind a small interface.

    complete(system, user)  -> LLMResponse          one shot
    stream(system, user)    -> Iterator[str]        text deltas as they arrive

The protocol is what the workflow depends on; the implementation is the
official OpenRouter SDK. Keeping the seam matters more than which vendor sits
behind it today -- a local MLX server or any other OpenAI-compatible endpoint
becomes a second class implementing the same two methods, and nothing above
this module changes.

Three guardrails, each earned by a measured failure while benchmarking six
models on this exact task:

  1. response_format=json_object. Without it, half the models wrapped their
     JSON in prose or markdown fences and the parse failed.
  2. finish_reason is CHECKED. A truncated response is valid-looking JSON right
     up to where it is cut off, so json.loads raises something that looks like
     a model failure. It is not -- it is max_tokens set too low, and the fix is
     different. That mistake made my first benchmark report two capable models
     as incapable.
  3. Retry on transport failure. One bad sample is not a broken model.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..config import Settings

log = logging.getLogger(__name__)

DIM, OFF = "\x1b[2m", "\x1b[0m"


class LLMError(Exception):
    """Any failure reaching or understanding the model."""


@dataclass
class LLMResponse:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str = ""
    seconds: float = 0.0
    model: str = ""

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"

    def json(self) -> dict[str, Any]:
        """Parse as JSON, naming truncation as its own failure."""
        if self.truncated:
            raise LLMError(
                f"response hit the token limit ({self.completion_tokens} generated). "
                f"A max_tokens problem, not a model problem -- the JSON is cut off "
                f"mid-structure."
            )
        body = self.text.strip()
        try:
            return json.loads(body[body.index("{") : body.rindex("}") + 1])
        except (ValueError, json.JSONDecodeError) as e:
            raise LLMError(f"response was not JSON: {e}. Got: {body[:160]!r}") from e


class LLMClient(Protocol):
    """What the workflow needs."""

    def complete(
        self, *, system: str, user: str, max_tokens: int = 4000, json_object: bool = True
    ) -> LLMResponse: ...

    def stream(
        self, *, system: str, user: str, max_tokens: int = 4000, json_object: bool = True
    ) -> Iterator[str]: ...


@dataclass
class OpenRouterClient:
    """The official OpenRouter SDK behind the LLMClient protocol."""

    settings: Settings
    model: str | None = None
    trace: bool = False
    retries: int = 2
    temperature: float = 0.0
    """Zero by default. This is extraction and analysis, not writing: the same
    filing should yield the same answer, and a run you cannot reproduce is not
    an audit trail.

    Caveat worth knowing: temperature 0 is greedy decoding, NOT a guarantee of
    identical output from a hosted provider. Batching, MoE expert routing and
    floating-point non-determinism on the server mean the same request can
    still differ. It removes the sampling noise, not all of it.

    It also removed a real failure: at 0.2 the same question truncated at 8,000
    tokens on one run and finished in 720 on the next.
    """
    calls: list[LLMResponse] = field(default_factory=list)
    """Every response, for cost reporting and for tests to assert on."""

    def __post_init__(self) -> None:
        if not self.settings.llm_api_key:
            raise LLMError(
                "DUEDILIGENCE_LLM_API_KEY is not set. Put it in .env, or in "
                "~/.config/duediligence/.env to apply everywhere."
            )
        from openrouter import OpenRouter

        self.model = self.model or self.settings.llm_model
        self.temperature = self.settings.llm_temperature
        self._client = OpenRouter(api_key=self.settings.llm_api_key)

    # ── requests ─────────────────────────────────────────────────────
    def _kwargs(self, system: str, user: str, max_tokens: int, json_object: bool) -> dict:
        kw: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": self.temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if json_object:
            kw["response_format"] = {"type": "json_object"}
        return kw

    def complete(
        self, *, system: str, user: str, max_tokens: int = 4000, json_object: bool = True
    ) -> LLMResponse:
        """One completion, retrying transport failures and truncation.

        Truncation is retried with MORE ROOM, not refused. The first version
        refused on the reasoning that an identical request truncates
        identically -- true at temperature 0, false at 0.2, and this runs at
        0.2 for a reason. Observed: the same question truncated at 8,000 tokens
        on one run and finished in 720 on the next. Refusing turned an
        occasional long answer into a permanently missing one.
        """
        budget = max_tokens
        last: Exception | None = None

        for attempt in range(self.retries + 1):
            self._trace_out(system, user, budget, streaming=False)
            try:
                t0 = time.time()
                res = self._client.chat.send(**self._kwargs(system, user, budget, json_object))
                resp = self._to_response(res, time.time() - t0)
                self.calls.append(resp)
                self._trace_in(resp)
                if not resp.truncated:
                    return resp
                if attempt == self.retries:
                    raise LLMError(
                        f"response still truncated at max_tokens={budget} after "
                        f"{attempt + 1} attempts"
                    )
                budget *= 2
                log.warning("truncated; retrying with max_tokens=%d", budget)
                continue
            except LLMError:
                raise
            except Exception as e:  # noqa: BLE001 -- network and provider shapes
                last = e
                log.warning("LLM attempt %d failed: %s", attempt + 1, e)
                time.sleep(1 + attempt)
        raise LLMError(f"LLM call failed after {self.retries + 1} attempts: {last}")

    def stream(
        self, *, system: str, user: str, max_tokens: int = 4000, json_object: bool = True
    ) -> Iterator[str]:
        """Yield text deltas as they arrive.

        Worth having for the answer call: a long generation otherwise looks
        like a hang, and a streamed request cannot hit a request timeout the
        way a slow non-streaming one can.
        """
        self._trace_out(system, user, max_tokens, streaming=True)
        t0 = time.time()
        parts: list[str] = []
        finish = ""
        kw = self._kwargs(system, user, max_tokens, json_object)
        try:
            with self._client.chat.send(stream=True, **kw) as events:
                for chunk in events:
                    for choice in chunk.choices or []:
                        piece = getattr(choice.delta, "content", None)
                        if piece:
                            parts.append(piece)
                            yield piece
                        if choice.finish_reason:
                            finish = choice.finish_reason
        except Exception as e:
            raise LLMError(f"streaming failed: {type(e).__name__}: {e}") from e

        resp = LLMResponse(
            text="".join(parts),
            completion_tokens=len("".join(parts)) // 4,   # estimate; no usage on stream
            finish_reason=finish,
            seconds=time.time() - t0,
            model=self.model or "",
        )
        self.calls.append(resp)
        self._trace_in(resp)

    def _to_response(self, res, seconds: float) -> LLMResponse:
        if not res.choices:
            raise LLMError("the model returned no choices")
        choice = res.choices[0]
        usage = res.usage
        return LLMResponse(
            text=(choice.message.content or "") if choice.message else "",
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
            finish_reason=choice.finish_reason or "",
            seconds=seconds,
            model=res.model or self.model or "",
        )

    # ── tracing ──────────────────────────────────────────────────────
    def _trace_out(self, system: str, user: str, max_tokens: int, *, streaming: bool) -> None:
        if not self.trace:
            return
        how = "stream" if streaming else "send"
        print(
            f"{DIM}[llm] -> {how} {self.model}  system={len(system) // 4:,} tok  "
            f"user={len(user) // 4:,} tok  max_tokens={max_tokens:,}{OFF}"
        )
        first = next((ln for ln in user.splitlines() if ln.strip()), "")
        print(f"{DIM}[llm]    {first[:110]}{OFF}")

    def _trace_in(self, r: LLMResponse) -> None:
        if not self.trace:
            return
        print(
            f"{DIM}[llm] <- {r.seconds:.1f}s  in={r.prompt_tokens:,} "
            f"out={r.completion_tokens:,}  finish={r.finish_reason}{OFF}"
        )
        print(f"{DIM}[llm]    {r.text.strip()[:150]}{OFF}")

    @property
    def total_tokens(self) -> tuple[int, int]:
        return (
            sum(c.prompt_tokens for c in self.calls),
            sum(c.completion_tokens for c in self.calls),
        )


def make_llm(settings: Settings, model: str | None = None, *, trace: bool = False) -> LLMClient:
    return OpenRouterClient(settings=settings, model=model, trace=trace)
