"""Usage accounting: token estimation + UsageTracker.

Split from llm_utils; stdlib-only so nothing cycles back."""
import json
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional
import logging
from custom_logger import setup_logging


# Note: Woefully underutilized

logger = setup_logging("usage_tracker", level="WARNING")
exc_logger = setup_logging("ExceptionLogger", level="ERROR")


def size_bytes(value) -> int:
    import pickle
    try:
        return len(pickle.dumps(value))
    except Exception as ex:
        exc_logger.info(ex, stack_info=True)

        return len(str(value))

try:
    import tiktoken
    encoding = tiktoken.get_encoding("cl100k_base") # or your model's encoding
    def estimate_tokens(messages: list) -> int:
        return sum(len(encoding.encode(json.dumps(m, default=str))) for m in messages)
except ImportError:
    logger.warning("Could not import tiktoken. Using len(str(m)) as a fallback.")
    def estimate_tokens(messages: list) -> int:
        return sum(size_bytes(m) for m in messages) // 4

@dataclass
class UsageTracker:
    _window: deque = field(default_factory=deque, repr=False, init=False, compare=False)
    prompt_tokens: int = 0
    prompt_estimated: bool = False
    completion_tokens: int = 0
    calls: int = 0
    last_prompt_tokens: int = 0
    context_limit: int = 4096
    per_turn: list = field(default_factory=list)
    last_call_timestamp: float = 0

    tokens_per_minute: Optional[int] = None
    requests_per_second: Optional[float] = None

    # rolling-window bookkeeping: (timestamp, prompt, completion)
    WINDOW_SECONDS: float = 60.0
    max_history: int = 1000


    def set_usage_limits(self, tokens_per_minute=None, requests_per_second=None):
        self.tokens_per_minute = tokens_per_minute
        self.requests_per_second = requests_per_second
        logger.info(f"Usage limits set to {tokens_per_minute=}, {requests_per_second=}")

    def _prune(self, now: float) -> None:
        cutoff = now - self.WINDOW_SECONDS
        while self._window and self._window[0][0] < cutoff:
            self._window.popleft()

        if len(self.per_turn) > self.max_history:
            self.per_turn = self.per_turn[-self.max_history:]

    def record(self, usage, turn: int | None = None,
               messages: list | None = None) -> None:
        if usage is None and not messages:
            return
        p = getattr(usage, "prompt_tokens", 0) if usage is not None else 0
        p = p or 0
        c = getattr(usage, "completion_tokens", 0) if usage is not None else 0
        c = c or 0
        # P2: p==0 fallback prefers a FRESH estimate of the request we just
        # sent over the stale last-known prompt size.
        if p == 0 and messages:
            p = estimate_tokens(messages)
            self.prompt_estimated = True
        elif p == 0 and self.last_prompt_tokens:
            p = self.last_prompt_tokens
            self.prompt_estimated = True

        now = time.time()
        self.prompt_tokens += p
        self.completion_tokens += c
        self.calls += 1
        self.last_prompt_tokens = p
        self.last_call_timestamp = now
        _per_turn = {"turn": turn, "prompt": p, "completion": c, "ts": now}
        self.per_turn.append(_per_turn)
        self._window.append((now, p, c))
        logger.info(_per_turn)
        self._prune(now)



    def refresh_estimate(self, messages: list) -> None:
        """P3: re-point context accounting at the CURRENT message list
        (e.g. after trim/compaction) without counting a phantom call."""
        self.last_prompt_tokens = estimate_tokens(messages)
        self.prompt_estimated = True

    # ---- context window (unchanged semantics) ----
    @property
    def context_pct(self) -> float:
        if not self.context_limit:
            return 0.0
        return 100.0 * self.last_prompt_tokens / self.context_limit

    @property
    def remaining_context_tokens(self) -> int:
        return self.context_limit - self.last_prompt_tokens

    @property
    def remaining_tokens(self) -> int:
        return self.context_limit - self.last_prompt_tokens


    # ---- rate limits over the rolling window ----
    @property
    def tokens_used_in_window(self) -> int:
        self._prune(time.time())
        return sum(p + c for _, p, c in self._window)

    @property
    def requests_used_in_window(self) -> int:
        self._prune(time.time())
        return len(self._window)

    @property
    def limits_enabled(self) -> bool:
        return bool(self.tokens_per_minute or self.requests_per_second)

    @property
    def remaining_tpm(self) -> int:
        """Remaining tokens in the window; returns a large sentinel when unlimited."""
        if not self.tokens_per_minute:
            return sys.maxsize          # or float("inf") if you prefer
        return max(0, self.tokens_per_minute - self.tokens_used_in_window)

    @property
    def remaining_rps(self) -> int:
        if not self.requests_per_second:
            return sys.maxsize
        now = time.time()
        recent = sum(1 for ts, _, _ in self._window if now - ts < 1.0)
        allowance = max(1, int(self.requests_per_second))
        return max(0, allowance - recent)

    def __repr__(self):
        return "<UsageTracker " + json.dumps({
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "calls": self.calls,
            "last_prompt_tokens": self.last_prompt_tokens,
            "context_limit": self.context_limit,
            "context_pct": self.context_pct,
            "per_turn": self.per_turn,
            "last_call_timestamp": self.last_call_timestamp,
            "tokens_per_minute": self.tokens_per_minute,
            "requests_per_second": self.requests_per_second,
            "remaining_tpm": self.remaining_tpm,
            "remaining_rps": self.remaining_rps,
            "remaining_context_tokens": self.remaining_context_tokens,
            "prompt_estimated": self.prompt_estimated,
            "rate_limited": self.rate_limited(),
            "requests_used_in_window": self.requests_used_in_window,
            "tokens_used_in_window": self.tokens_used_in_window
        })

    def rate_limited(self) -> bool:
        # TESTS IF RATE LIMITS EXIST. YOU
        limits_configured = (
            bool(self.tokens_per_minute)
            or bool(self.requests_per_second)
        )

        return limits_configured

    def limit_reached(self) -> bool:

        limit_reached = (
            self.remaining_tpm == 0
            or self.remaining_rps == 0
        )

        return self.rate_limited() and limit_reached


    def summary(self) -> str:
        return (
            f"calls={self.calls} "
            f"in={self.prompt_tokens} out={self.completion_tokens} "
            f'{"[est.] " if self.prompt_estimated else ""}'
            f"ctx={self.last_prompt_tokens}/{self.context_limit} "
            f"({self.context_pct:.0f}%)"
            f"{'' if not self.limits_enabled else f" tpm={self.remaining_tpm} rps={self.remaining_rps}"}"

        )

    def inspect_context(self, messages, tools=None):
        return {
            "message_count": len(messages),
            "role_counts": {
                role: sum(1 for m in messages if m.get("role") == role)
                for role in {m.get("role") for m in messages}
            },
            "content_chars": sum(
                len(str(m.get("content") or ""))
                for m in messages
            ),
            "tool_count": len(tools or []),
        }
