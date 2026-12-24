"""BackendAdapter wrapping request_chat_completion for OutputRecovery."""

from __future__ import annotations

from typing import Any, List, Optional

from chat_helpers import request_chat_completion
from llm_utils import Message
from tools.output_recovery import BackendAdapter, GenerationResponse


class ChatCompletionRecoveryAdapter(BackendAdapter):
    def __init__(
        self,
        state: Any,
        base_messages: List[dict[str, Any] | Message],
        *,
        tools: Optional[List[Any]] = None,
        tool_choice: Any = "auto",
    ) -> None:
        self.state = state
        self.base_messages = list(base_messages)
        self.tools = tools
        self.tool_choice = tool_choice

    def slice_tail(self, text: str, max_tokens: int) -> str:
        window = max(1, max_tokens * 4)
        return text[-window:] if len(text) > window else text

    def generate(self, prompt: str, *, max_tokens: Optional[int] = None) -> GenerationResponse:
        tail_guard = self.slice_tail(prompt, 1024) if len(prompt) > 4096 else prompt
        msgs = self.base_messages + [{"role": "user", "content": tail_guard}]
        resp = request_chat_completion(
            self.state,
            msgs,
            tools=self.tools,
            tool_choice=self.tool_choice,
            max_tokens=max_tokens,
        )
        choice = resp.choices[0]
        raw_text = choice.message.content or ""
        finish_reason = choice.finish_reason or "unknown"
        tokens = getattr(getattr(resp, "usage", None), "completion_tokens", None)
        return GenerationResponse(
            raw_text=raw_text,
            finish_reason=finish_reason,  # type: ignore[arg-type]
            output_tokens=tokens,
        )
