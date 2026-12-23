from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from tools.output_recovery import (
    BackendAdapter,
    GenerationResponse,
    OutputRecovery,
    RecoveryConfig,
    ToolExecutionGuard,
)


@dataclass
class FakeAdapter(BackendAdapter):
    scripted: list[GenerationResponse] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    sleep_s: float = 0.0

    def generate(self, prompt: str, *, max_tokens: int | None = None) -> GenerationResponse:
        self.prompts.append(prompt)
        if self.sleep_s:
            time.sleep(self.sleep_s)
        if not self.scripted:
            return GenerationResponse(raw_text="{}", finish_reason="stop", output_tokens=1)
        return self.scripted.pop(0)

    def slice_tail(self, text: str, max_tokens: int) -> str:
        window = max(1, max_tokens * 4)
        return text[-window:]


USER_SCHEMA = {
    "type": "object",
    "required": ["name", "age", "enabled"],
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string"},
        "age": {"type": "integer"},
        "enabled": {"type": "boolean"},
        "bio": {"type": "string"},
    },
}


def test_1_valid_response_zero_extra_llm_calls() -> None:
    adapter = FakeAdapter()
    recovery = OutputRecovery(adapter)
    resp = GenerationResponse(raw_text='{"name": "Alice", "age": 32, "enabled": true}', finish_reason="stop")

    result = recovery.recover(resp, USER_SCHEMA)

    assert result.status == "ok"
    assert result.value == {"name": "Alice", "age": 32, "enabled": True}
    assert result.attempts == []
    assert adapter.prompts == []


def test_2_fenced_and_trailing_comma_json_recovers_locally() -> None:
    adapter = FakeAdapter()
    recovery = OutputRecovery(adapter)
    resp = GenerationResponse(
        raw_text=(
            'Sure, here it is:\n```json\n'
            '{"name": "Alice, Jr.", "age": 32, "enabled": true, "bio": "likes ] commas",}\n'
            "```\nThanks!"
        ),
        finish_reason="stop",
    )

    result = recovery.recover(resp, USER_SCHEMA)

    assert result.status == "ok"
    assert result.value == {
        "name": "Alice, Jr.",
        "age": 32,
        "enabled": True,
        "bio": "likes ] commas",
    }
    assert adapter.prompts == []


def test_3_field_fallback_rejects_duplicates_and_ambiguous_coercion() -> None:
    recovery = OutputRecovery(FakeAdapter())

    dup_obj, dup_err = recovery.recover_fields("name: Alice\nname: Bob\nage: 32\nenabled: true", USER_SCHEMA)
    assert dup_obj is None
    assert "Duplicate" in (dup_err or "")

    bad_int, bad_int_err = recovery.recover_fields("name: Alice\nage: 32px\nenabled: true", USER_SCHEMA)
    assert bad_int is None
    assert "ambiguous" in (bad_int_err or "")


def test_3b_dedicated_field_fallback_prompt_after_retry() -> None:
    adapter = FakeAdapter(
        scripted=[
            GenerationResponse(raw_text="{still broken json", finish_reason="stop", output_tokens=20),
            GenerationResponse(
                raw_text="name: Alice\nage: 32\nenabled: true\nbio: null",
                finish_reason="stop",
                output_tokens=15,
            ),
        ]
    )
    schema = {
        "type": "object",
        "required": ["name", "age", "enabled"],
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string"},
            "age": {"type": "integer"},
            "enabled": {"type": "boolean"},
            "bio": {"type": ["string", "null"]},
        },
    }
    recovery = OutputRecovery(adapter, RecoveryConfig(max_retries=2, fallback_to_fields=True))
    result = recovery.recover(GenerationResponse(raw_text="{broken", finish_reason="stop"), schema)

    assert result.status == "ok"
    assert result.value == {"name": "Alice", "age": 32, "enabled": True, "bio": None}
    assert any("flat key: value lines" in p for p in adapter.prompts)


def test_4_truncated_string_with_quotes_newlines_and_eof_literal() -> None:
    adapter = FakeAdapter(
        scripted=[
            GenerationResponse(
                raw_text=json.dumps({"action": "append", "text": ' says "hi" and mentions EOF\nline 2'}),
                finish_reason="stop",
                output_tokens=25,
            ),
            GenerationResponse(raw_text='{"action": "eof"}', finish_reason="stop", output_tokens=5),
        ]
    )
    recovery = OutputRecovery(adapter)
    resp = GenerationResponse(
        raw_text='{"name": "Alice", "age": 32, "enabled": true, "bio": "Bot',
        finish_reason="length",
    )

    result = recovery.recover(resp, USER_SCHEMA)

    assert result.status == "ok"
    assert result.value == {
        "name": "Alice",
        "age": 32,
        "enabled": True,
        "bio": 'Bot says "hi" and mentions EOF\nline 2',
    }


def test_6_enforces_retry_and_timeout_bounds() -> None:
    adapter = FakeAdapter(
        scripted=[
            GenerationResponse(raw_text="{bad", finish_reason="stop", output_tokens=50),
            GenerationResponse(raw_text="{bad", finish_reason="stop", output_tokens=50),
        ],
        sleep_s=0.05,
    )
    cfg = RecoveryConfig(max_retries=5, recovery_timeout_ms=60)
    recovery = OutputRecovery(adapter, cfg)

    result = recovery.recover(GenerationResponse(raw_text="{bad", finish_reason="stop"), USER_SCHEMA)

    assert result.status == "failed"
    assert len(adapter.prompts) <= 3


def test_7_mutating_tool_call_runs_only_once() -> None:
    guard = ToolExecutionGuard()
    calls = 0

    def charge_card() -> str:
        nonlocal calls
        calls += 1
        return "txn_123"

    executed_1, res_1 = guard.run_once("call_abc", charge_card, mutating=True)
    executed_2, res_2 = guard.run_once("call_abc", charge_card, mutating=True)

    assert executed_1 is True
    assert executed_2 is False
    assert calls == 1
    assert res_1 == res_2 == "txn_123"


def test_duplicate_json_key_detected_as_duplicate_field() -> None:
    adapter = FakeAdapter(
        scripted=[
            GenerationResponse(
                raw_text='{"name": "Alice", "age": 32, "enabled": true}',
                finish_reason="stop",
                output_tokens=15,
            )
        ]
    )
    recovery = OutputRecovery(adapter, RecoveryConfig(max_retries=1))
    resp = GenerationResponse(
        raw_text='{"name": "Alice", "name": "Mallory", "age": 32, "enabled": true}',
        finish_reason="stop",
    )

    result = recovery.recover(resp, USER_SCHEMA)

    assert result.status == "ok"
    assert result.value == {"name": "Alice", "age": 32, "enabled": True}
    assert result.attempts[0].error_category == "DUPLICATE_FIELD"
