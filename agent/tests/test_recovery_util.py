from __future__ import annotations

import threading

from tools.recovery_util import (
    ToolExecutionGuard,
    coerce_scalar,
    extract_partial_json_fields,
    identify_truncated_string_field,
    parse_json_strict,
    repair_json_syntax,
    strip_overlap,
)


def test_repair_json_syntax_fences_and_trailing_commas() -> None:
    raw = 'Note:\n```json\n{"a": "x, ]", "b": [1, 2,],}\n```\nDone.'
    repaired = repair_json_syntax(raw)
    parsed, err, dup = parse_json_strict(repaired)
    assert err is None
    assert dup is None
    assert parsed == {"a": "x, ]", "b": [1, 2]}


def test_parse_json_strict_detects_duplicate_keys() -> None:
    parsed, err, dup = parse_json_strict('{"name": "Alice", "name": "Mallory"}')
    assert err is None
    assert dup == "name"
    assert parsed == {"name": "Mallory"}


def test_extract_partial_json_fields_keeps_scalars_and_truncated_string() -> None:
    raw = '{"name": "Alice", "age": 32, "enabled": true, "bio": "Bot'
    fields = extract_partial_json_fields(raw)
    assert fields == {"name": "Alice", "age": 32, "enabled": True, "bio": "Bot"}
    assert identify_truncated_string_field(raw, {"properties": {"bio": {"type": "string"}}}) == "bio"


def test_coerce_scalar_conservative_rules() -> None:
    assert coerce_scalar("32", {"type": "integer"}) == (32, None)
    assert coerce_scalar("true", {"type": "boolean"}) == (True, None)
    assert coerce_scalar("null", {"type": ["string", "null"]}) == (None, None)

    val, err = coerce_scalar("yes", {"type": "boolean"})
    assert val is None
    assert "ambiguous" in (err or "")

    val2, err2 = coerce_scalar("32px", {"type": "integer"})
    assert val2 is None
    assert "ambiguous" in (err2 or "")


def test_strip_overlap_preserves_repeated_words_and_strips_echo() -> None:
    chunk, ok = strip_overlap("She had ", "had a plan.", min_overlap_chars=3)
    assert ok is True
    assert chunk == "had a plan."

    deduped, ok2 = strip_overlap("The system ran smoothly", "ran smoothly after patch.", min_overlap_chars=3)
    assert ok2 is True
    assert deduped == " after patch."


def test_tool_execution_guard_thread_safe_single_run() -> None:
    guard = ToolExecutionGuard()
    calls = 0
    calls_lock = threading.Lock()
    barrier = threading.Barrier(8)

    def mutating_op() -> str:
        nonlocal calls
        with calls_lock:
            calls += 1
        return "ok_tx"

    results: list[tuple[bool, object]] = []
    results_lock = threading.Lock()

    def worker() -> None:
        barrier.wait()
        outcome = guard.run_once("tx_1", mutating_op, mutating=True)
        with results_lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert calls == 1
    assert sum(1 for executed, _ in results if executed) == 1
    assert all(val == "ok_tx" for _, val in results)
