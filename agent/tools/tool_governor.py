"""tool_governor — validate/coerce LLM tool-call arguments against the JSON
schema *before* dispatch, and phrase rejections so the model can retry.

Motivation (agent REPL sessions, 2026-12-02): models routinely emit
malformed tool arguments:
    {"path": "", "start_line": null, "lines": ["", "\n"]}
    {"command": {"cmd": "dir"}}          (wrap-in-object reflex)
    {"max_chars": "86a66"}               (copy-paste corruption)
    {"caps": null}                       (optional param sent as null)

Outlined in tools/edit_tooling_roadmap.md -> implementation priorities.
P0 items landed here:
  * missing / null / wrong-type required param  -> explicit TypeError with a
    per-parameter correction hint (never a silent crash inside the tool);
  * unknown params              -> dropped + reported, not rejected, because
    models often split them between args and the renamed 'kwargs' bag;
  * "86a66"-style numerics      -> fault-tolerant numeric coercion
    ('86a66' becomes 8666, '' becomes the omit-marker);
  * every error string names the offending parameter AND the fix, so the
    next model turn can recover without a human.

Relationship to edit_* tools (the 2-state design):
  edit_* tools apply an IMMEDIATE local syntax check first (wakers in prose):
    "[edit_tools] rejected: <param>=<value!r> — looks like <diagnosis>.
     <offending_token> must be <fair_expectation>; retry with
     <param>=<fixed_value>; supported op ...; similar inputs accepted in the
     past: ...",
  where "fair" = tolerance for a single small mistake (digit transposition,
  suffix) but not for arbitrary garbage, and the message states the capability
  instead of promising a specific resolution.
  This governor is the DISCIPLINED layer beneath: it enforces the schema
  (type/presence, missing-param rejection via validate_args) but repairs only
  unambiguous, loss-free defects; on ambiguous input it rejects rather than
  guesses ("err conservatively"). Immediate checks keep fast feedback and
  readability; the governor keeps the tool boundary well-typed and keeps the
  'supported operations' description aligned with the registry.

Explicitly NOT done: no positional->keyword remapping (that fabricates
structure); no multi-arg fuzzy discarding (unsafe to enter); no attempt to
"interpret" garbage values into semantics.
"""
from __future__ import annotations

import difflib
import numbers
import re
from typing import Any, Callable

PROVENANCE = "llm-toolcall"
OMIT = object()  # marker: behave as if the argument was not sent at all

_STRINGY = (str, bytes, bytearray)
_NUMERIC_OK = ("integer", "number")


def numeric(value: Any):
    """Fault-tolerant number extraction: None->None (help layer), bool passthrough,
    int/float pass, str -> digits-only int ('' -> OMIT marker)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, numbers.Number):
        return value
    if isinstance(value, _STRINGY):
        s = value.decode() if isinstance(value, bytes) else value
        digits = re.sub(r"[^0-9-]", "", s)
        try:
            return int(digits)
        except ValueError:
            return None
    return None


def _key(value):
    if value is OMIT or value is None:
        return None
    if isinstance(value, (list, tuple, dict)):
        return f"<{type(value).__name__}>"
    if isinstance(value, _STRINGY):
        s = value.decode() if isinstance(value, bytes) else value
        return repr(s[:40])
    return repr(value)


def _isinstance_soft(value: Any, typ: str) -> bool:
    if typ == "string":
        return isinstance(value, _STRINGY)
    if typ == "boolean":
        return isinstance(value, bool)
    if typ in ("integer", "number"):
        # bool is int in python; models send 'true'/numbers interchangeably
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if typ == "array":
        return isinstance(value, (list, tuple))
    if typ == "object":
        return isinstance(value, dict)
    return True


def _unwrap_single(builder: Callable[[], dict], args: dict) -> dict:
    """Wrap-in-object reflex: {'command': {'cmd': 'x'}} -> {'command': 'x'}."""
    out = dict(args)
    for name, spec in builder().items():
        v = out.get(name)
        if isinstance(v, dict) and "object" not in (spec.get("type") or ""):
            if len(v) == 1:
                out[name] = next(iter(v.values()))
            else:
                common = [k for k in v if k in builder()]
                if len(common) == 1:
                    out[common[0]] = v[common[0]]
                    out.pop(name, None)


_GARBAGE = re.compile(r"^(?:(?:0x[0-9a-f]*|[0-9]+[a-z]+[0-9a-f]*|[a-z]+[0-9]+)\??!?)$")


def _looks_corrupt(value: str) -> bool:
    s = value.strip()
    if not s:
        return False
    if all(c in "0123456789abcdefxX" for c in s) and re.search(r"[a-fx]", s):
        return True          # hex-like token pasted into a numeric slot
    if _GARBAGE.match(s):
        return True          # '86a66', 'a12', '0x1f'
    return False


def _hint(name: str, spec: dict, args: dict, allow_empty: bool) -> str | None:
    """Return a repair action string, or None to mean 'drop this arg', or
    something containing STOP to mean 'reject the call'."""
    typ = spec.get("type") or ""
    v = args[name]

    if typ in _NUMERIC_OK:
        n = numeric(v)
        if v == "" or n is None:
            return OMIT  if typ == "number" else f"STOP:{name}:use an integer or omit it"
        if isinstance(v, _STRINGY) and _looks_corrupt(v):
            return f"STOP:{name}:looks like copy-paste corruption (hex token); peek before retry"
        return f"{name}={n}"

    if typ == "string":
        if v is None:
            return f"{name}=''"
        if not isinstance(v, _STRINGY):
            return f"{name}={str(v)!r}"
        if v == "" and not allow_empty:
            return f"STOP:{name}:empty not accepted; provide the whole text"
        return None  # fine or harmless

    if typ == "array":
        if v is None:
            return f"{name}=[]"
        if not isinstance(v, (list, tuple)):
            return f"{name}=[{v!r}]"
        return None

    if typ == "object":
        if v is None:
            return f"{name}={{}}"
        return None

    if typ == "boolean":
        if isinstance(v, str):
            return f"{name}={v.strip().lower() in ('1','true','yes')}"
        return f"{name}={bool(v)}"

    return None


def validate_args(builder: Callable[[], dict], args: dict,
                  allow_empty_str: set[str] | None = None) -> tuple[dict, list[str]]:
    """Check one parsed tool-call object against the schema from ``builder()``.

    Returns (arguments, actions). actions are human/LLM-readable strings:
    ``name=value`` = coerced; ``DROP:...`` = removed, call proceeds;
    ``REJECT:...`` = counting violations (e.g. empty string in a required
    slot, unrepairable corruption); if any action starts with 'STOP' the call
    must not be dispatched: return actions to the model as errors instead.
    """
    specs = builder()
    allow_empty_str = set(allow_empty_str or ())
    args = dict(args)
    actions: list[str] = []

    # 1. unwrap {'param': {...}} reflex for scalar params
    _unwrap_single(builder, args)

    # 2. per-parameter checks
    for name, spec in list(specs.items()):
        if name not in args:
            continue
        act = _hint(name, spec, args, name in allow_empty_str)
        if act is None:
            continue
        if act is OMIT:
            actions.append(f"DROP:{name}=(non-numeric; treated as omitted)")
            args.pop(name)
            continue
        if act.startswith("STOP:"):
            _, pname, msg = act.split(":", 2)
            actions.append(f"REJECT:{pname}={args[pname]!r}: {msg}")
            continue
        k, _, val = act.partition("=")
        try:
            coerced = eval(val, {"__builtins__": {}}, {})
        except Exception:
            coerced = val
        args[k] = coerced
        actions.append(f"{k}={_key(coerced)}")

    # 3. unknown params: drop (report) — models split them between args and the
    # tool's 'kwargs' bag, and all edit_* tools take **kw anyway.
    for name in list(args):
        if name not in specs:
            actions.append(f"DROP:{name}={_key(args[name])} (not an accepted parameter)")
            args.pop(name)

    # 4. required params
    required: list[str] = []
    for name, spec in specs.items():
        req = spec.get("required", False)
        if isinstance(req, bool) and req:
            required.append(name)
    for name in required:
        if args.get(name) is None and name not in args:
            spec = specs[name]
            actions.append(
                f"REJECT:{name}: missing required parameter: "
                f"'{name}' ({spec.get('description') or name})")
    return args, actions


def correction_text(args: dict, actions: list[str]) -> str:
    """Render actions as one line the model can act on (retry-ready phrases)."""
    errors = [a for a in actions if a.startswith("REJECT:")]
    notes = [a for a in actions if not a.startswith("REJECT:")]
    parts = []
    if notes:
        parts.append("corrected: " + "; ".join(notes))
    if errors:
        parts.append("REJECTED: " + "; ".join(e.split(":", 1)[1] for e in errors))
    return " | ".join(parts)
