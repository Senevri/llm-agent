from dataclasses import dataclass, field, Field
import time
import re
import os
import httpx2
from typing import Optional, Iterable, Dict, Any, Deque, Callable
import sys
from collections import deque

import logging
from pathlib import Path

from custom_logger import setup_logging

logger = setup_logging()


SCRIPT_DIR = Path(__file__).parent.resolve()


def get_skills_root():
    """Determine the root directory for skills."""
    # Check environment variable first
    potential_paths = [

        os.getenv("SKILLS_ROOT"),
        SCRIPT_DIR.parent / "data" / ".skills" ,
        Path("/workspace/.skills")
    ]

    for path in potential_paths:
        if path and Path(path).exists():

            path = Path(path)
            break
    else:
        path = Path.cwd() / ".skills"
    logger.info(f"Using skills root: {path}")
    path.mkdir(parents=True, exist_ok=True)
    return str(path)

SKILLS_ROOT = get_skills_root()

try:
    import tiktoken
    encoding = tiktoken.get_encoding("cl100k_base") # or your model's encoding
    def estimate_tokens(messages: list) -> int:
        return sum(len(encoding.encode(str(m))) for m in messages)
except ImportError:
    logger.warning("Could not import tiktoken. Using len(str(m)) as a fallback.")
    def estimate_tokens(messages: list) -> int:
        return sum(size_bytes(m) for m in messages) // 4

def decode_output(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8", errors="replace")

def _role(m: Any) -> str:
    if isinstance(m, dict):
        return str(m.get("role", ""))
    return str(getattr(m, "role", ""))


def _relative_paths_helper(path: str) -> str:
    if isinstance(path, Path):
        path=str(path)
    if not ("/" in path or "\\" in path):
        # if path.startswith(".\\") or path.startswith(r"./"):
        #     path = path.lstrip("./\\")
        path = str(Path(path).resolve())
    return path

def clean_text(content, msg):
    if "\0" in content:
        logger.debug("NUL!, %s", msg)
        return content.replace("\0", "<NUL>")
    return content

OAI_ALLOWED_KEYS = [
        k.strip() for k in
        "role, content, name, tool_calls, tool_call_id, refusal, audio, function_call".split(",")
        ]


# TODO: Migrate messages from plain dicts to this dataclass
@dataclass
class Message:
    role: str
    content: str # | list[dict] | None
    timestamp: float = field(default_factory=time.time)
    send_time: float | None = None
    params: dict = field(default_factory=dict)
    origin: str | None = None
    profile: str | None = None


    def to_dict(self):
        return {
            "role": self.role,
            "content": self.content,
            "timestamp": self.timestamp,
            "send_time": self.send_time,
            "params": self.params,
        }

    # slower, compatible
    def __iter__(self):
        return iter(self.to_dict().items())


def _normalize_message_to_openai_dict(message: dict, extra_keys = []) -> dict:
    # if isinstance(message, Message):
    #     message = message.to_dict()
    allowed_keys = extra_keys + OAI_ALLOWED_KEYS
    return {k:v for k, v in message.items() if k in allowed_keys}

def normalize_to_openai_dict(messages) -> list[dict]:
    normalized = []
    for message in messages:
        if isinstance(message, Message):
            message = message.to_dict()
        message = {k:v for k, v in message.items() if k in OAI_ALLOWED_KEYS}
        normalized.append(message)
    return normalized

def _future_n_t_o_d(messages) -> list[dict]:
    # def normalize_to_openai_dict(messages) -> list[dict]:
    allowed_keys = {
        "role", "content", "name",
        "tool_calls", "tool_call_id",
        "refusal", "audio",
        "function_call",
    }

    return [
        {k: v for k, v in message.items() if k in allowed_keys}
        for message in (
            msg.to_dict() if isinstance(msg, Message) else msg
            for msg in messages
        )
    ]

def normalize_messages( messages, provider):
    normalized = []

    for i, message in enumerate(messages):
        try:
            msg = dict(message)
        except (TypeError, ValueError) as err:
            errmsg = f"Malformed message at index {i}: type={type(message).__name__} value={message}"
            logger.error(errmsg)
            raise ValueError(errmsg)
            # normalized.append({"role": "system", "content": f"ERROR: {str(message)}", "error": "ValueError"})
            # continue # NOTE! THis might be super very unsafe

        # FIXME: backend specific prompts ok, but responsibility where?
        if provider=="aihorde":
            messages[0]["content"] += "\nWhen writing files, write no more than 20 lines at a time, and save often"

        extra_keys = ["reasoning_content"] if provider not in ["mistral"] else []
        msg = _normalize_message_to_openai_dict(msg, extra_keys)
        assert msg
        if content:=msg.get("content"):
            if isinstance(content, str):
                content = clean_text(content, msg)
            elif isinstance(content, list):
                content = [
                    {**part, "text": clean_text(part["text"], msg)}
                    if (
                        isinstance(part, dict)
                        and isinstance(part.get("text"), str)
                        )
                    else part
                    for part in content
                ]
            msg["content"] = content
        normalized.append(msg)
    return normalized


def discover_candidate_dir(start: Path, test: Path):
    candidate_dir = start
    for i in range(0,4):
        if (candidate_dir / test).is_dir():
            return candidate_dir
        candidate_dir = candidate_dir.parent
    return candidate_dir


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
        self.per_turn.append({"turn": turn, "prompt": p, "completion": c, "ts": now})
        self._window.append((now, p, c))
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

def robust_json_extract(text: str) -> Optional[Dict[str, Any]]:
    if not isinstance(text, str):
        return None

    # Primary method: Find the outermost braces. This handles nested JSON perfectly.
    start = text.find("{")
    end = text.rfind("}")

    json_str: Optional[str] = None
    if start != -1 and end != -1 and end > start:
        json_str = text[start:end + 1]
    else:
        logger.debug("stripping markdown fences")
        # Fallback: Try to strip markdown fences if no braces found (shouldn't happen)
        pattern = r"```(?:json)?\s*(\{.*\})\s*```" # Note: greedy .* instead of .*?
        match = re.search(pattern, text, re.DOTALL)
        if match:
            json_str = match.group(1)
        else:
            return None

    try:
        parsed = json.loads(json_str)
        if isinstance(parsed, dict) or isinstance(parsed, list):
            return parsed
        return None
    except json.JSONDecodeError as e:
        logger.error(f"JSON Decode failed on extracted string: {e}\nString snippet: {json_str[:200]}")
    balanced = balanced_braces_extract(text)
    if isinstance(balanced, dict):
        return balanced
    if isinstance(balanced, str):
        try:
            parsed = json.loads(balanced)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    return None

_THINK_ANY_RE = re.compile(r"<think>(.*?)(?:</think>|$)", flags=re.DOTALL | re.IGNORECASE)

def extract_thinking_blocks(text: str) -> list[str]:
    return [m.group(1).strip() for m in _THINK_ANY_RE.finditer(text) if m.group(1).strip()]

# 2. Caller / worker concern: sanitize LLM reasoning blocks before extracting


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_OPEN_THINK_RE = re.compile(r"<think>.*", flags=re.DOTALL | re.IGNORECASE)


def strip_thinking(text: str) -> str:
    """Remove <think> blocks (including unclosed ones from token truncation)."""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _OPEN_THINK_RE.sub("", cleaned)
    return cleaned.strip()

def balanced_braces_extract(text: str) -> Optional[str]:
    start = text.find("{")
    if start == -1:
        return None

    count = 0
    in_string = False
    escaped = False

    for i in range(start, len(text)):
        char = text[i]

        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "{":
            count += 1
        elif char == "}":
            count -= 1

            if count == 0:
                return text[start:i + 1]

    return None


def parse_profile_json_resilient(
    raw_content: str,
    *,
    repair_fn: Optional[Callable] = None,
) -> Optional[Dict[str, Any]]:
    """
    Extract a dict from flaky LLM output.
    `repair_fn(broken_text: str) -> str` is an optional fallback LLM/heuristic call.
    """
    if not raw_content or not raw_content.strip():
        return None

    candidates = [
        raw_content,
        strip_thinking(raw_content),
    ]

    for candidate in candidates:
        if not candidate:
            continue
        try:
            extracted = robust_json_extract(candidate)
            if isinstance(extracted, str):
                parsed = json.loads(extracted)
            elif isinstance(extracted, dict):
                parsed = extracted
            else:
                parsed = None

            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue

    # Last resort: ask a repair function (e.g., low-temp or no-thinking LLM call)
    if repair_fn is not None:
        try:
            repaired_raw = repair_fn(strip_thinking(raw_content))
            repaired_clean = strip_thinking(repaired_raw or "")
            extracted = robust_json_extract(repaired_clean)
            parsed = json.loads(extracted) if isinstance(extracted, str) else extracted
            if isinstance(parsed, dict):
                return parsed
        except Exception as e:
            logger.warning(f"Profile JSON repair failed: {e}")

    return None


def size_bytes(value):
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode("utf-8", errors="replace"))
    if isinstance(value, dict):
        return sum(size_bytes(k) + size_bytes(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return sum(size_bytes(item) for item in value)
    return len(str(value).encode("utf-8", errors="replace"))


def discover_context_window(base_url: str, model: str, default: int = 4096, backend="ollama") -> int:
    """Served context window from Ollama's native API. Falls back to
    /api/show (model max) then to the server default. base_url is the
    OpenAI-compat URL, e.g. http://host:11434/v1; we strip /v1."""
    if backend in ["ollama", "ollama_cloud"]:
        return discover_ollama_context_window(base_url, model, default)
    elif backend in ["openai", "aihorde", "openrouter"]:
        return discover_openai_context_window(base_url, model, default)
    elif backend == "mistral":
        return discover_mistral_context_window(base_url, model, default)
    elif backend in ["koboldcpp", "llamacpp"]:
        return discover_llama_context_window(base_url, model, default)

def discover_ollama_context_window(base_url, model, default=4096):
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root.removesuffix("/v1")

    # 1. Live served value — the one that actually matters.
    try:
        r = httpx2.get(f"{root}/api/ps", timeout=5)
        r.raise_for_status()
        for m in r.json().get("models", []):
            if m.get("name") == model or m.get("model") == model:
                return int(m["context_length"])
    except Exception:
        pass

    # 2. Model max, even if not loaded. Scan arch-prefixed keys.
    try:
        r = httpx2.post(f"{root}/api/show", json={"model": model}, timeout=5)
        r.raise_for_status()
        info = r.json().get("model_info", {})
        for k, v in info.items():
            if k.endswith(".context_length") and isinstance(v, int):
                return v
    except Exception:
        pass

    # 3. Server default. 4096 on recent builds, 2048 on older ones.
    return default



def discover_llama_context_window(base_url, model, default=4096):
    # NOTE: also  curl -s localhost:5001/props | jq -r .default_generation_settings.n_ctx
    assert base_url.startswith("http"), "base_url must be a full URL, e.g. http://localhost:5001/v1"
    url = base_url.removesuffix("/v1") + "/props"
    try:
        response = httpx2.get(url, timeout=10)
        response.raise_for_status()
        props = response.json()
        ctx_size = props["default_generation_settings"]["n_ctx"]
    except Exception as e:
        logger.error(f"Failed to retrieve context size from {base_url}: {e}")
        ctx_size = None
    if __name__ == "__main__":
        logger.info("LLaMA context window size: %s", ctx_size)
    return ctx_size or default


def discover_mistral_context_window(base_url, model, default=4096):
    # todo: not implemented
    return discover_openai_context_window(base_url, model, default)

def get_openai_models(base_url, api_key):
    root = base_url.rstrip("/")
    if not root.endswith("/v1"):
        root = f"{root}/v1"

    # Resolve API key from arguments or environment
    resolved_api_key = api_key or os.getenv("OPENAI_API_KEY")

    headers = {}
    if resolved_api_key:
        headers["Authorization"] = f"Bearer {resolved_api_key}"
    try:
        # Query the standard OpenAI-compatible model list endpoint
        r = httpx2.get(f"{root}/models", headers=headers, timeout=5)
        r.raise_for_status()

        return r.json().get("data", [])
    except Exception:
        # Silently fail and fall back to default (network error, bad key, or endpoint doesn't support it)
        pass

def discover_openai_context_window(
    base_url: str,
    model: str,
    default: int = 32768,
    api_key: Optional[str] = None
) -> int:
    """
    Discovers the context window for a given model via the OpenAI-compatible /v1/models endpoint.
    Works natively with Mistral, OpenAI, and other providers that expose `context_window` in their model list.

    :param base_url: The OpenAI-compat URL (e.g., "https://api.mistral.ai/v1" or "http://localhost:11434/v1")
    :param model: The model name (e.g., "mistral-small-latest")
    :param default: Fallback context window if the API call fails or the field is missing.
    :param api_key: Optional API key. Falls back to MISTRAL_API_KEY or OPENAI_API_KEY env vars.
    """
    ctx = default
    # Ensure base_url is clean and points to the /v1 endpoint
    models_data = get_openai_models(base_url, api_key)
    if not models_data:
        return default

    contex_window_keys = ["context_window", "n_ctx", "max_tokens", "context_length"]
    try:
        for m in models_data:
            # OpenAI/Mistral use "id" for the model identifier
            if m.get("id") == model:
                for i in contex_window_keys:
                    if i in m:
                        ctx = int(m[i])
                        break

            elif model in m.get("id", ""):
                for i in contex_window_keys:
                    if i in m:
                        ctx = int(m[i])
                        break

    except Exception:
        # Silently fail and fall back to default (network error, bad key, or endpoint doesn't support it)
        pass

    logger.info(f"OpenAI Context size: {ctx}")

    return ctx

import json
try:
    from jsonschema import Draft202012Validator

    def validate_llm_json(response: str, schema: dict): # type: ignore
        try:
            data = json.loads(response)
        except json.JSONDecodeError as e:
            return False, None, [f"Invalid JSON syntax: {e}"]

        validator = Draft202012Validator(schema)
        errors = list(validator.iter_errors(data))

        if errors:
            messages = [
                f"{'.'.join(map(str, e.absolute_path))}: {e.message}"
                for e in errors
            ]
            return False, data, messages

        return True, data, []

except ImportError:
    logger.warning("Failed to import jsonschema. Some features may not work.")
    def validate_llm_json(response: str, schema: dict):
        return True, None, []

import json
import re
from pathlib import Path
from typing import Optional, Tuple


def salvage_text_arg(raw_args: str, key: str = "text") -> Optional[str]:
    """
    Best-effort recovery when `json.loads(raw_args)` fails due to truncation
    inside a JSON string field like {"text": "..."}.
    """
    if not raw_args:
        return None

    # 1. Try normal JSON first
    try:
        data = json.loads(raw_args)
        if isinstance(data, dict) and isinstance(data.get(key), str):
            return data[key]
    except json.JSONDecodeError:
        pass

    # 2. Locate `<key>": "`
    pattern = rf'"{re.escape(key)}"\s*:\s*"'
    match = re.search(pattern, raw_args)
    if not match:
        return None

    buf = raw_args[match.end():]

    # 3. Walk char-by-char so we stop cleanly before a dangling backslash
    #    or unclosed Unicode escape at the truncation point.
    out = []
    i = 0
    n = len(buf)
    escapes = {
        '"': '"',
        "\\": "\\",
        "/": "/",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
    }

    while i < n:
        ch = buf[i]
        if ch == '"':
            # Reached an unescaped closing quote
            break
        if ch != "\\":
            out.append(ch)
            i += 1
            continue

        # Backslash encountered: need at least one more char
        if i + 1 >= n:
            break

        esc = buf[i + 1]
        if esc in escapes:
            out.append(escapes[esc])
            i += 2
        elif esc == "u":
            # Need 4 hex digits (\uXXXX)
            hex_digits = buf[i + 2 : i + 6]
            if len(hex_digits) < 4:
                break
            try:
                out.append(chr(int(hex_digits, 16)))
                i += 6
            except ValueError:
                break
        else:
            out.append(esc)
            i += 2

    recovered = "".join(out)
    return recovered if recovered else None


def extract_append_blocks(text: str) -> list[Tuple[Optional[str], str]]:
    """
    Plain-text "blab and capture" extractor.
    Syntax:
        [[APPEND: notes/review.md]]
        content here...
        [[/APPEND]]
    (If closing tag is missing due to 512-token truncation, captures to EOF.)
    """
    if not text:
        return []

    pattern = re.compile(
        r"\[\[APPEND(?::\s*([^\]]+?))?\]\]\s*\n?(.*?)(?:\[\[/APPEND\]\]|\Z)",
        re.DOTALL,
    )
    results = []
    for m in pattern.finditer(text):
        target = m.group(1).strip() if m.group(1) else None
        body = m.group(2)
        # Trim a single trailing newline before a closing tag if present
        if body.endswith("\n"):
            body = body[:-1]
        if body:
            results.append((target, body))
    return results


def append_to_file(path: Path, text: str, ensure_newline: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        if ensure_newline and path.exists() and path.stat().st_size > 0:
            with path.open("rb") as rb:
                rb.seek(-1, 2)
                if rb.read(1) != b"\n":
                    f.write("\n")
        f.write(text)
        if ensure_newline and not text.endswith("\n"):
            f.write("\n")

if __name__ == "__main__":

    msg = Message("user", "testing testing")
    print(dict(msg))
    exit()
    # Example usage of discover_context_window for different backends

    print("Ollama context window:", discover_context_window("http://localhost:11434/v1", "mistral-small-latest", backend="ollama"))
    #print("OpenAI context window:", discover_context_window("https://api.openai.com/v1", "gpt-4", backend="openai"))
    print("OpenAI context window:", discover_context_window("https://localhost:8080/v1", "gpt-4", backend="openai"))
    print("Mistral context window:", discover_context_window("https://api.mistral.ai/v1", "mistral-small-latest", backend="mistral"))
    print("LLaMA context window:", discover_context_window("http://localhost:5001/v1", "llama-2-7b-chat", backend="llamacpp"))
    print("OpenAI Models:", get_openai_models("http://localhost:8080/v1", "00000000"))

    print(UsageTracker.__annotations__.get("_window", "<MISSING>"))
    print(type(UsageTracker.__dict__.get("_window")))
    t = UsageTracker()
    print(type(t._window))
