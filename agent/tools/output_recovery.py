"""Structured LLM Output Recovery orchestrator."""

from __future__ import annotations

import json
import time
from typing import Any

from .recovery_util import (
    BackendAdapter,
    FailureCategory,
    GenerationResponse,
    RecoveryAttempt,
    RecoveryConfig,
    RecoveryResult,
    SemanticValidator,
    StrategyName,
    ToolExecutionGuard,
    coerce_object,
    coerce_scalar,
    extract_partial_json_fields,
    identify_truncated_string_field,
    is_flat_scalar_schema,
    parse_json_strict,
    repair_json_syntax,
    strip_overlap,
    validate_structural,
)

__all__ = [
    "BackendAdapter",
    "FailureCategory",
    "GenerationResponse",
    "OutputRecovery",
    "RecoveryAttempt",
    "RecoveryConfig",
    "RecoveryResult",
    "SemanticValidator",
    "StrategyName",
    "ToolExecutionGuard",
]


class OutputRecovery:
    def __init__(self, adapter: BackendAdapter, config: RecoveryConfig | None = None) -> None:
        self.adapter = adapter
        self.config = config or RecoveryConfig()

    def recover(
        self,
        response: GenerationResponse,
        schema: dict[str, Any],
        semantic_validator: SemanticValidator | None = None,
        *,
        task_prompt: str = "",
    ) -> RecoveryResult:
        start = time.monotonic()
        attempts: list[RecoveryAttempt] = []
        spent_tokens = 0

        def expired() -> bool:
            return (time.monotonic() - start) * 1000.0 >= self.config.recovery_timeout_ms

        def remaining_tokens() -> int:
            return self.config.max_total_recovery_tokens - spent_tokens

        def finish(
            status: str,
            value: dict[str, Any] | None = None,
            error: str | None = None,
        ) -> RecoveryResult:
            return RecoveryResult(
                status=status,  # type: ignore[arg-type]
                value=value,
                attempts=attempts,
                final_error=error,
                total_recovery_tokens=spent_tokens,
                elapsed_ms=(time.monotonic() - start) * 1000.0,
            )

        current = response

        # 1. Fast path: parse & validate without extra LLM calls (reject duplicate keys).
        parsed, parse_err, dup_key = parse_json_strict(current.raw_text)
        if parsed is not None and dup_key is None:
            val_ok, _, _ = validate_structural(parsed, schema)
            if val_ok:
                sem_errors = semantic_validator(parsed) if semantic_validator else []
                if not sem_errors:
                    return finish("ok", value=parsed)

        # 2. Zero-LLM deterministic syntax repair.
        repaired_text = repair_json_syntax(current.raw_text)
        if repaired_text != current.raw_text:
            rep_parsed, rep_err, rep_dup = parse_json_strict(repaired_text)
            err_msg = rep_err
            if rep_parsed is not None and rep_dup is None:
                val_ok, val_errors, _ = validate_structural(rep_parsed, schema)
                if val_ok:
                    sem_errors = semantic_validator(rep_parsed) if semantic_validator else []
                    if not sem_errors:
                        attempts.append(
                            RecoveryAttempt(
                                strategy="syntax_repair",
                                error_category="SYNTAX_ERROR",
                                raw_response=repaired_text,
                                finish_reason=current.finish_reason,
                                succeeded=True,
                            )
                        )
                        return finish("ok", value=rep_parsed)
                    err_msg = "; ".join(sem_errors)
                else:
                    err_msg = "; ".join(val_errors)
            elif rep_dup is not None:
                err_msg = f"Duplicate JSON key: {rep_dup}"
            attempts.append(
                RecoveryAttempt(
                    strategy="syntax_repair",
                    error_category="DUPLICATE_FIELD" if rep_dup else "SYNTAX_ERROR",
                    raw_response=repaired_text,
                    finish_reason=current.finish_reason,
                    succeeded=False,
                    error_message=err_msg,
                )
            )
            current = GenerationResponse(
                raw_text=repaired_text,
                finish_reason=current.finish_reason,
                output_tokens=current.output_tokens,
            )
            parsed, parse_err, dup_key = rep_parsed, rep_err, rep_dup

        # 3. Conservative coercion on already-parsed dict.
        if parsed is not None and dup_key is None and self.config.coerce_types:
            coerced, coerce_errors = coerce_object(parsed, schema)
            if not coerce_errors:
                val_ok, _, _ = validate_structural(coerced, schema)
                sem_errors = semantic_validator(coerced) if (val_ok and semantic_validator) else []
                if val_ok and not sem_errors:
                    return finish("ok", value=coerced)

        # 4. Bounded recovery loop.
        retries_used = 0
        field_fallback_used = False

        while not expired() and remaining_tokens() > 0:
            category = self._classify_failure(current, schema, semantic_validator, dup_key=dup_key)

            if category == "TRUNCATED":
                field_name = identify_truncated_string_field(current.raw_text, schema)
                if field_name is not None:
                    cont_val, cont_attempts, cont_tokens = self._continue_string_field(
                        current.raw_text,
                        field_name,
                        schema,
                        task_prompt=task_prompt,
                        start_time=start,
                        spent_tokens=spent_tokens,
                    )
                    spent_tokens += cont_tokens
                    attempts.extend(cont_attempts)
                    if cont_val is not None:
                        val_ok, _, _ = validate_structural(cont_val, schema)
                        sem_errors = semantic_validator(cont_val) if (val_ok and semantic_validator) else []
                        if val_ok and not sem_errors:
                            return finish("ok", value=cont_val)
                        current = GenerationResponse(raw_text=json.dumps(cont_val), finish_reason="stop")
                        parsed, parse_err, dup_key = cont_val, None, None
                        continue

            if (
                category in ("SYNTAX_ERROR", "TYPE_MISMATCH", "MISSING_FIELD", "UNKNOWN_FIELD")
                and self.config.fallback_to_fields
                and is_flat_scalar_schema(schema)
                and retries_used >= 1
                and not field_fallback_used
            ):
                field_fallback_used = True
                reconstructed, fb_err = self.recover_fields(current.raw_text, schema)
                fb_resp: GenerationResponse | None = None

                if reconstructed is None and remaining_tokens() > 0:
                    fb_prompt = self._build_field_fallback_prompt(
                        task_prompt=task_prompt,
                        schema=schema,
                        previous_output=current.raw_text,
                    )
                    fb_resp = self.adapter.generate(fb_prompt, max_tokens=min(1024, max(64, remaining_tokens())))
                    if fb_resp.output_tokens is not None:
                        spent_tokens += max(0, fb_resp.output_tokens)
                    reconstructed, fb_err = self.recover_fields(fb_resp.raw_text, schema)

                if reconstructed is not None:
                    val_ok, val_errors, _ = validate_structural(reconstructed, schema)
                    sem_errors = semantic_validator(reconstructed) if (val_ok and semantic_validator) else []
                    if val_ok and not sem_errors:
                        attempts.append(
                            RecoveryAttempt(
                                strategy="field_fallback",
                                error_category=category,
                                raw_response=fb_resp.raw_text if fb_resp else current.raw_text,
                                finish_reason=fb_resp.finish_reason if fb_resp else current.finish_reason,
                                tokens_used=fb_resp.output_tokens if fb_resp else None,
                                succeeded=True,
                            )
                        )
                        return finish("ok", value=reconstructed)
                    fb_err = "; ".join(val_errors + sem_errors)

                attempts.append(
                    RecoveryAttempt(
                        strategy="field_fallback",
                        error_category=category,
                        raw_response=fb_resp.raw_text if fb_resp else current.raw_text,
                        finish_reason=fb_resp.finish_reason if fb_resp else current.finish_reason,
                        tokens_used=fb_resp.output_tokens if fb_resp else None,
                        succeeded=False,
                        error_message=fb_err,
                    )
                )

            if retries_used >= self.config.max_retries:
                break
            if category == "SEMANTIC_ERROR" and not self.config.allow_semantic_retry:
                break

            retries_used += 1
            strategy: StrategyName = "semantic_retry" if category == "SEMANTIC_ERROR" else "retry"
            err_detail = parse_err or self._validation_summary(current.raw_text, schema, semantic_validator)
            prompt = self._build_retry_prompt(
                task_prompt=task_prompt,
                schema=schema,
                previous_output=current.raw_text,
                category=category,
                error_detail=err_detail,
            )
            next_resp = self.adapter.generate(prompt, max_tokens=min(2048, max(64, remaining_tokens())))
            if next_resp.output_tokens is not None:
                spent_tokens += max(0, next_resp.output_tokens)

            repaired_next = repair_json_syntax(next_resp.raw_text)
            next_parsed, next_err, next_dup = parse_json_strict(repaired_next)

            if next_parsed is not None and next_dup is None:
                c_errs: list[str] = []
                if self.config.coerce_types:
                    next_parsed, c_errs = coerce_object(next_parsed, schema)
                val_ok, v_errs, _ = validate_structural(next_parsed, schema)
                sem_errs = semantic_validator(next_parsed) if (val_ok and not c_errs and semantic_validator) else []
                if not c_errs and val_ok and not sem_errs:
                    attempts.append(
                        RecoveryAttempt(
                            strategy=strategy,
                            error_category=category,
                            raw_response=next_resp.raw_text,
                            finish_reason=next_resp.finish_reason,
                            tokens_used=next_resp.output_tokens,
                            succeeded=True,
                        )
                    )
                    return finish("ok", value=next_parsed)
                next_err = "; ".join(c_errs + v_errs + sem_errs)
            elif next_dup is not None:
                next_err = f"Duplicate JSON key: {next_dup}"

            attempts.append(
                RecoveryAttempt(
                    strategy=strategy,
                    error_category=category,
                    raw_response=next_resp.raw_text,
                    finish_reason=next_resp.finish_reason,
                    tokens_used=next_resp.output_tokens,
                    succeeded=False,
                    error_message=next_err,
                )
            )
            current = next_resp
            parsed, parse_err, dup_key = next_parsed, next_err, next_dup

        final_err = (
            attempts[-1].error_message
            if attempts and attempts[-1].error_message
            else (parse_err or "Recovery exhausted")
        )
        return finish("failed", error=final_err)

    def recover_fields(self, raw_text: str, schema: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        props: dict[str, Any] = schema.get("properties", {})
        allow_additional = schema.get("additionalProperties", True)
        seen_keys: set[str] = set()
        result: dict[str, Any] = {}
        parsed_any = False

        for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
            line = raw_line.strip()
            if not line or line.startswith("```"):
                continue
            if ":" not in line:
                return None, f"Line {line_no}: missing ':' delimiter"
            key, val_part = line.split(":", 1)
            key = key.strip()
            if not key:
                return None, f"Line {line_no}: empty key"
            if key in seen_keys:
                return None, f"Duplicate field: {key}"
            seen_keys.add(key)
            parsed_any = True

            if key not in props:
                if allow_additional is False:
                    return None, f"Unknown field: {key}"
                result[key] = val_part.lstrip()
                continue

            val_str = val_part[1:] if val_part.startswith(" ") else val_part
            coerced_val, err = coerce_scalar(val_str, props[key])
            if err is not None:
                return None, f"Field '{key}': {err}"
            result[key] = coerced_val

        if not parsed_any:
            return None, "No key: value lines found"
        return result, None

    def _continue_string_field(
        self,
        partial_raw: str,
        field_name: str,
        schema: dict[str, Any],
        *,
        task_prompt: str,
        start_time: float,
        spent_tokens: int,
    ) -> tuple[dict[str, Any] | None, list[RecoveryAttempt], int]:
        attempts: list[RecoveryAttempt] = []
        tokens_added = 0

        prefix_obj = extract_partial_json_fields(partial_raw)
        existing_val = prefix_obj.get(field_name, "")
        if not isinstance(existing_val, str):
            return None, attempts, tokens_added

        for _ in range(self.config.max_continuations):
            if (time.monotonic() - start_time) * 1000.0 >= self.config.recovery_timeout_ms:
                break
            if spent_tokens + tokens_added >= self.config.max_total_recovery_tokens:
                break
            if len(existing_val) >= self.config.max_field_length:
                break

            tail = self.adapter.slice_tail(existing_val, self.config.continuation_context_tokens)
            prompt_lines = [
                f'Continue the truncated JSON string field "{field_name}".',
                f"Trailing context (DO NOT repeat or rewrite): {tail!r}",
                "Respond with ONLY one JSON object:",
                '{"action": "append", "text": "<continuation>"}',
                "or",
                '{"action": "eof"}',
            ]
            if task_prompt:
                prompt_lines.append(f"Context task: {task_prompt}")

            remaining = max(64, self.config.max_total_recovery_tokens - (spent_tokens + tokens_added))
            resp = self.adapter.generate("\n".join(prompt_lines), max_tokens=min(1024, remaining))
            if resp.output_tokens is not None:
                tokens_added += max(0, resp.output_tokens)

            envelope, env_err, _ = parse_json_strict(repair_json_syntax(resp.raw_text))
            if not isinstance(envelope, dict) or envelope.get("action") not in ("append", "eof"):
                attempts.append(
                    RecoveryAttempt(
                        strategy="continue_string",
                        error_category="TRUNCATED",
                        raw_response=resp.raw_text,
                        finish_reason=resp.finish_reason,
                        tokens_used=resp.output_tokens,
                        succeeded=False,
                        error_message=env_err or "Invalid continuation envelope",
                    )
                )
                continue

            if envelope["action"] == "eof":
                attempts.append(
                    RecoveryAttempt(
                        strategy="continue_string",
                        error_category="TRUNCATED",
                        raw_response=resp.raw_text,
                        finish_reason=resp.finish_reason,
                        tokens_used=resp.output_tokens,
                        succeeded=True,
                    )
                )
                prefix_obj[field_name] = existing_val
                if self.config.coerce_types:
                    coerced_prefix, c_errs = coerce_object(prefix_obj, schema)
                    if not c_errs:
                        prefix_obj = coerced_prefix
                val_ok, _, _ = validate_structural(prefix_obj, schema)
                return (prefix_obj if val_ok else None), attempts, tokens_added

            chunk = envelope.get("text", "")
            if not isinstance(chunk, str):
                attempts.append(
                    RecoveryAttempt(
                        strategy="continue_string",
                        error_category="TRUNCATED",
                        raw_response=resp.raw_text,
                        finish_reason=resp.finish_reason,
                        tokens_used=resp.output_tokens,
                        succeeded=False,
                        error_message="Envelope 'text' must be a string",
                    )
                )
                continue

            deduped_chunk, overlap_ok = strip_overlap(
                existing_val,
                chunk,
                min_overlap_chars=self.config.min_overlap_chars,
            )
            if not overlap_ok:
                attempts.append(
                    RecoveryAttempt(
                        strategy="continue_string",
                        error_category="TRUNCATED",
                        raw_response=resp.raw_text,
                        finish_reason=resp.finish_reason,
                        tokens_used=resp.output_tokens,
                        succeeded=False,
                        error_message="Ambiguous overlap in continuation",
                    )
                )
                continue

            existing_val = (existing_val + deduped_chunk)[: self.config.max_field_length]
            attempts.append(
                RecoveryAttempt(
                    strategy="continue_string",
                    error_category="TRUNCATED",
                    raw_response=resp.raw_text,
                    finish_reason=resp.finish_reason,
                    tokens_used=resp.output_tokens,
                    succeeded=True,
                )
            )
            if resp.finish_reason != "length" and len(chunk) == 0:
                break

        prefix_obj[field_name] = existing_val
        if self.config.coerce_types:
            coerced_prefix, c_errs = coerce_object(prefix_obj, schema)
            if not c_errs:
                prefix_obj = coerced_prefix
        val_ok, _, _ = validate_structural(prefix_obj, schema)
        return (prefix_obj if val_ok else None), attempts, tokens_added

    def _classify_failure(
        self,
        resp: GenerationResponse,
        schema: dict[str, Any],
        semantic_validator: SemanticValidator | None,
        *,
        dup_key: str | None = None,
    ) -> FailureCategory:
        if resp.finish_reason == "length":
            return "TRUNCATED"
        parsed, err, parsed_dup = parse_json_strict(repair_json_syntax(resp.raw_text))
        effective_dup = dup_key or parsed_dup
        if parsed is None:
            if err and "Unterminated string" in err:
                return "TRUNCATED"
            return "SYNTAX_ERROR" if err else "UNKNOWN"
        if effective_dup is not None:
            return "DUPLICATE_FIELD"
        ok, _, cat = validate_structural(parsed, schema)
        if not ok:
            return cat
        if semantic_validator and semantic_validator(parsed):
            return "SEMANTIC_ERROR"
        return "NONE"

    def _validation_summary(
        self,
        raw_text: str,
        schema: dict[str, Any],
        semantic_validator: SemanticValidator | None,
    ) -> str:
        parsed, err, dup_key = parse_json_strict(repair_json_syntax(raw_text))
        if parsed is None:
            return err or "Invalid JSON"
        errs: list[str] = []
        if dup_key is not None:
            errs.append(f"Duplicate JSON key: {dup_key}")
        _, s_errs, _ = validate_structural(parsed, schema)
        errs.extend(s_errs)
        if semantic_validator:
            errs.extend(semantic_validator(parsed))
        return "; ".join(errs) or "Validation failed"

    def _build_field_fallback_prompt(self, *, task_prompt: str, schema: dict[str, Any], previous_output: str) -> str:
        props = list(schema.get("properties", {}).keys())
        lines = [
            "JSON serialization failed. Return ONLY flat key: value lines (one field per line).",
            f"Allowed fields: {', '.join(props)}",
            f"Schema: {json.dumps(schema)}",
            f"Previous output (truncated): {previous_output[:600]!r}",
        ]
        if task_prompt:
            lines.append(f"Original task: {task_prompt}")
        return "\n".join(lines)

    def _build_retry_prompt(
        self,
        *,
        task_prompt: str,
        schema: dict[str, Any],
        previous_output: str,
        category: FailureCategory,
        error_detail: str,
    ) -> str:
        parts = [
            "Your previous structured output failed validation.",
            f"Failure category: {category}",
            f"Error: {error_detail}",
            f"Expected JSON schema: {json.dumps(schema)}",
            f"Previous output (truncated to 1000 chars): {previous_output[:1000]!r}",
        ]
        if task_prompt:
            parts.append(f"Original task: {task_prompt}")
        parts.append("Return ONLY a valid JSON object matching the schema.")
        return "\n".join(parts)
