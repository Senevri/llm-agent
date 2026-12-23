"""Deterministic parsing, coercion, overlap, and guard utilities for output recovery."""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Protocol

FinishReason = Literal["stop", "length", "tool_calls", "content_filter", "unknown"]
FailureCategory = Literal[
    "NONE",
    "TRUNCATED",
    "SYNTAX_ERROR",
    "TYPE_MISMATCH",
    "MISSING_FIELD",
    "UNKNOWN_FIELD",
    "DUPLICATE_FIELD",
    "SEMANTIC_ERROR",
    "UNKNOWN",
]
StrategyName = Literal[
    "syntax_repair",
    "retry",
    "field_fallback",
    "continue_string",
    "semantic_retry",
]

SemanticValidator = Callable[[dict[str, Any]], list[str]]

_FENCE_SEARCH_RE = re.compile(
    r"```(?:json)?\s*\n(.*?)\n```",
    re.DOTALL | re.IGNORECASE,
)
_SCALAR_FIELD_RE = re.compile(
    r'"([^"]+)"\s*:\s*(true|false|null|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*(?:,|(?="))',
)


@dataclass(frozen=True)
class GenerationResponse:
    raw_text: str
    finish_reason: FinishReason = "unknown"
    output_tokens: int | None = None


class BackendAdapter(Protocol):
    def generate(self, prompt: str, *, max_tokens: int | None = None) -> GenerationResponse:
        """Execute a single completion call for retry or continuation."""
        ...

    def slice_tail(self, text: str, max_tokens: int) -> str:
        """Return trailing context from `text` using tokenizer or char fallback."""
        ...


@dataclass
class RecoveryConfig:
    max_retries: int = 2
    max_continuations: int = 3
    continuation_context_tokens: int = 32
    max_field_length: int = 16_000
    max_total_recovery_tokens: int = 4_000
    recovery_timeout_ms: int = 15_000
    coerce_types: bool = True
    fallback_to_fields: bool = True
    allow_semantic_retry: bool = True
    min_overlap_chars: int = 3


@dataclass
class RecoveryAttempt:
    strategy: StrategyName
    error_category: FailureCategory
    raw_response: str
    finish_reason: FinishReason
    tokens_used: int | None = None
    succeeded: bool = False
    error_message: str | None = None


@dataclass
class RecoveryResult:
    status: Literal["ok", "failed"]
    value: dict[str, Any] | None = None
    attempts: list[RecoveryAttempt] = field(default_factory=list)
    final_error: str | None = None
    total_recovery_tokens: int = 0
    elapsed_ms: float = 0.0


class ToolExecutionGuard:
    """Thread-safe guard preventing duplicate execution of tool calls across recovery loops."""

    def __init__(self, max_entries: int = 10_000) -> None:
        self._lock = threading.Lock()
        self._executed_keys: set[str] = set()
        self._results: dict[str, Any] = {}
        self._order: list[str] = []
        self._max_entries = max_entries

    def run_once(
        self,
        execution_key: str,
        fn: Callable[[], Any],
        *,
        mutating: bool = True,
    ) -> tuple[bool, Any]:
        """Returns (executed_now, result). If already executed, skips `fn`."""
        with self._lock:
            if execution_key in self._executed_keys:
                return False, self._results.get(execution_key)
        result = fn()
        if mutating:
            with self._lock:
                if execution_key in self._executed_keys:
                    return False, self._results.get(execution_key)
                if len(self._order) >= self._max_entries:
                    evicted = self._order.pop(0)
                    self._executed_keys.discard(evicted)
                    self._results.pop(evicted, None)
                self._executed_keys.add(execution_key)
                self._results[execution_key] = result
                self._order.append(execution_key)
        return True, result


def strip_trailing_commas_quote_aware(text: str) -> str:
    out: list[str] = []
    in_string = False
    escaped = False
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == ",":
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] in ("}", "]"):
                i += 1
                continue

        out.append(ch)
        i += 1

    return "".join(out)


def repair_json_syntax(text: str) -> str:
    fence_match = _FENCE_SEARCH_RE.search(text)
    cleaned = fence_match.group(1) if fence_match else text
    cleaned = strip_trailing_commas_quote_aware(cleaned)
    return cleaned.strip()


def parse_json_strict(text: str) -> tuple[dict[str, Any] | None, str | None, str | None]:
    dup_key: str | None = None

    def check_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal dup_key
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj and dup_key is None:
                dup_key = k
            obj[k] = v
        return obj

    try:
        data = json.loads(text, object_pairs_hook=check_pairs)
    except Exception as exc:
        return None, str(exc), None
    if not isinstance(data, dict):
        return None, "Expected top-level JSON object", None
    return data, None, dup_key


def matches_type(value: Any, expected: str | list[str] | None) -> bool:
    if expected is None:
        return True
    types = [expected] if isinstance(expected, str) else list(expected)
    for t in types:
        if t == "null" and value is None:
            return True
        if t == "string" and isinstance(value, str):
            return True
        if t == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if t == "boolean" and isinstance(value, bool):
            return True
        if t == "object" and isinstance(value, dict):
            return True
        if t == "array" and isinstance(value, list):
            return True
    return False


def validate_structural(
    obj: dict[str, Any],
    schema: dict[str, Any],
) -> tuple[bool, list[str], FailureCategory]:
    errors: list[str] = []
    props: dict[str, Any] = schema.get("properties", {})
    required: list[str] = schema.get("required", [])
    allow_additional = schema.get("additionalProperties", True)

    missing = [k for k in required if k not in obj]
    if missing:
        errors.append(f"Missing required fields: {', '.join(missing)}")
        return False, errors, "MISSING_FIELD"

    unknown = [k for k in obj if k not in props]
    if unknown and allow_additional is False:
        errors.append(f"Unknown fields: {', '.join(unknown)}")
        return False, errors, "UNKNOWN_FIELD"

    for key, field_schema in props.items():
        if key not in obj:
            continue
        val = obj[key]
        if not matches_type(val, field_schema.get("type")):
            errors.append(f"Field '{key}' expected {field_schema.get('type')}, got {type(val).__name__}")
        elif "enum" in field_schema and val not in field_schema["enum"]:
            errors.append(f"Field '{key}' not in enum")

    if errors:
        return False, errors, "TYPE_MISMATCH"
    return True, [], "NONE"


def coerce_scalar(raw: str, field_schema: dict[str, Any]) -> tuple[Any, str | None]:
    expected = field_schema.get("type")
    types = [expected] if isinstance(expected, str) else list(expected or [])
    s = raw.strip()

    if s.lower() == "null" and "null" in types:
        return None, None

    for t in types:
        if t == "string":
            return raw, None
        if t == "integer":
            if re.fullmatch(r"[+-]?\d+", s):
                return int(s), None
        if t == "number":
            if re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", s):
                return float(s), None
        if t == "boolean":
            if s.lower() == "true":
                return True, None
            if s.lower() == "false":
                return False, None

    return None, f"ambiguous value {raw!r} for type {expected}"


def coerce_object(obj: dict[str, Any], schema: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    props: dict[str, Any] = schema.get("properties", {})
    out = dict(obj)
    errors: list[str] = []
    for key, field_schema in props.items():
        if key not in out:
            continue
        val = out[key]
        expected = field_schema.get("type")
        if matches_type(val, expected):
            continue
        if isinstance(val, str):
            coerced, err = coerce_scalar(val, field_schema)
            if err is None:
                out[key] = coerced
            else:
                errors.append(f"Field '{key}': {err}")
        else:
            errors.append(f"Field '{key}': cannot coerce {type(val).__name__}")
    return out, errors


def is_flat_scalar_schema(schema: dict[str, Any]) -> bool:
    props: dict[str, Any] = schema.get("properties", {})
    if not props:
        return False
    allowed = {"string", "integer", "number", "boolean", "null"}
    for field_schema in props.values():
        t = field_schema.get("type")
        types = [t] if isinstance(t, str) else list(t or [])
        if not types or any(item not in allowed for item in types):
            return False
    return True


def scan_string_spans(raw_text: str) -> list[tuple[str, int, int, bool]]:
    """Quote-aware scan returning (key, value_start, value_end, is_closed)."""
    spans: list[tuple[str, int, int, bool]] = []
    i = 0
    n = len(raw_text)

    while i < n:
        if raw_text[i] != '"':
            i += 1
            continue
        key_start = i + 1
        j = key_start
        escaped = False
        key_closed = False
        while j < n:
            ch = raw_text[j]
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                key_closed = True
                break
            j += 1
        if not key_closed:
            break
        key_raw = raw_text[key_start:j]
        try:
            key = json.loads(f'"{key_raw}"')
        except Exception:
            key = key_raw

        k = j + 1
        while k < n and raw_text[k].isspace():
            k += 1
        if k < n and raw_text[k] == ":":
            k += 1
            while k < n and raw_text[k].isspace():
                k += 1
            if k < n and raw_text[k] == '"':
                val_start = k + 1
                m = val_start
                escaped = False
                val_closed = False
                while m < n:
                    ch = raw_text[m]
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        val_closed = True
                        break
                    m += 1
                spans.append((key, val_start, m, val_closed))
                i = m + 1 if val_closed else n
                continue
        i = j + 1
    return spans


def identify_truncated_string_field(raw_text: str, schema: dict[str, Any]) -> str | None:
    props: dict[str, Any] = schema.get("properties", {})
    spans = scan_string_spans(raw_text)
    if not spans:
        return None
    key, _, _, is_closed = spans[-1]
    if is_closed:
        return None
    field_schema = props.get(key, {})
    t = field_schema.get("type")
    types = [t] if isinstance(t, str) else list(t or [])
    return key if "string" in types else None


def extract_partial_json_fields(raw_text: str) -> dict[str, Any]:
    """Harvest string spans plus completed scalar/null literals before truncation."""
    out: dict[str, Any] = {}
    for key, start, end, _ in scan_string_spans(raw_text):
        raw_val = raw_text[start:end]
        try:
            out[key] = json.loads(f'"{raw_val}"')
        except Exception:
            out[key] = raw_val

    for match in _SCALAR_FIELD_RE.finditer(raw_text):
        key, literal = match.group(1), match.group(2)
        if key in out:
            continue
        try:
            out[key] = json.loads(literal)
        except Exception:
            pass
    return out

def strip_overlap(existing: str, continuation: str, *, min_overlap_chars: int = 3) -> tuple[str, bool]:
    max_len = min(len(existing), len(continuation))
    best_overlap = 0
    for size in range(1, max_len + 1):
        if existing.endswith(continuation[:size]):
            best_overlap = size

    if best_overlap < min_overlap_chars:
        return continuation, True

    if best_overlap == len(continuation):
        return "", True

    overlap = continuation[:best_overlap]
    trimmed = overlap.strip()
    # Preserve standalone repeated words across whitespace (e.g., "She had " + "had a plan.").
    if existing.endswith(" ") and trimmed.isalpha():
        return continuation, True

    return continuation[best_overlap:], True

