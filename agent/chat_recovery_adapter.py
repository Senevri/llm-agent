import json

from tools.output_recovery import (
    BackendAdapter,
    GenerationResponse,
    OutputRecovery,
)

from chat_helpers import request_chat_completion

class ChatCompletionRecoveryAdapter:
    def __init__(self, state, base_messages, *, tools=None, tool_choice="auto"):
        self.state = state
        self.base_messages = list(base_messages)
        self.tools = tools
        self.tool_choice = tool_choice

    def generate(self, prompt: str, *, max_tokens: int | None = None) -> GenerationResponse:
        msgs = self.base_messages + [{"role": "user", "content": prompt}]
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

    def slice_tail(self, text: str, max_tokens: int) -> str:
        window = max(1, max_tokens * 4)
        return text[-window:]
