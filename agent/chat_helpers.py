#!/usr/local/bin/python
"""
chat_helpers.py - extracted LLM-call plumbing from llm_repl.py (Steps 2-4 of the
chat_helpers extraction plan, 2026-12-02).

Design: plain functions + a duck-typed `state` object (the LLMRepl instance, or
anything exposing client/model/backend/notools/last_message_time), plus a ToolRunner
collaborator for the tool pipeline (registry + ui_post sink + api/lock/budget).
No base class, no UI dependency (sink is an injected callable).
llm_repl.LLMRepl._request_chat_completion / _execute_tools / _get_tool_results
are shims onto these so existing call sites (shutdown, send_message,
_apply_profile_update, focused_agent.py) keep their contract.
"""

import json
from json.decoder import JSONDecodeError
from json_repair import repair_json
import os
import secrets
import time
import threading
from typing import Any, Callable, Dict, List, Optional

from custom_logger import setup_logging, logging
from llm_utils import normalize_messages, estimate_tokens, Message, normalize_to_openai_dict
from compress import Compressor
from skill_system.tool_registry import ToolCallResult
from background_util import run_in_background, BackgroundProcess

MAX_CONTEXT_MESSAGES = int(os.getenv("LLM_REPL_MAX_CONTEXT", "40"))

from rich import box
from rich.panel import Panel

logger = setup_logging("ChatHelpers", level="INFO")
response_logger = setup_logging("Responses", level="WARNING")

def find_nuls(value, path="request"):
    """Debug probe: report NUL bytes hiding in the outbound request."""
    if isinstance(value, str):
        if "\x00" in value:
            logger.warning(f"NUL found in {path}: {value.index(chr(0))}")
    elif isinstance(value, dict):
        for key, item in value.items():
            find_nuls(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            find_nuls(item, f"{path}[{i}]")


def request_chat_completion(
        state,
        messages: List[Dict[str, Any] | Message],
        tools=None,
        tool_choice=None,
        temperature=None,
        reasoning_effort=None,
        max_tokens=None
        ):
    """
    Single outbound chat-completion call. Extracted verbatim from
    LLMRepl._request_chat_completion.

    Changes at extraction (decision record):
    * Dropped the mistral rate-limit preamble entirely
      (`if self.backend == "mistral": time.sleep(...)`). The sleep arithmetic
      was inverted (start - last <= 0, i.e. it never slept), and client-side
      pacing is obsolete now that request rates are handled by the backend.
    * `state.last_message_time` is still stamped on every call; nothing in the
      codebase reads it (a Message-class refactor is the known TODO at
      llm_repl.py:307).
    """
    find_nuls([messages, tools, tool_choice])
    state.last_message_time = time.time()
    # Route through the APIEndpoint.completions interface so per-endpoint
    # defaults (max_output_tokens, max_completion_tokens mapping,
    # continue-on-truncation) apply in one place. The raw SDK call remains
    # only as a fallback for callers without an endpoint handle.
    endpoint = getattr(getattr(state, "api", None), "endpoint", None)
    # fails if no client, ofc.
    # TODO: taskrouter with "chat"
    kwargs = dict(
        model=state.model,
        temperature=temperature,
        reasoning_effort=reasoning_effort,
        max_tokens=max_tokens,
        messages=normalize_messages(messages, state.backend),
    )
    if state.notools or os.getenv("BITNET", "0") == "1":
        if tools:
            logger.debug("tools suppressed (notools=%s)", state.notools)
    else:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice

    if endpoint is None:
        # Legacy AI Horde hack, fallback path only.
        if max_tokens is not None and getattr(state, "backend", None) == "aihorde":
            kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
        response = state.client.chat.completions.create(**kwargs)
    else:
        response = endpoint.completions(state.client, **kwargs)
    response_logger.debug("Usage: %r", response.usage)

    return response



TOOL_TIMEOUT = int(os.getenv("AGENT_TOOL_TIMEOUT", "60"))

class ToolRunner:
    """
    Executes model-requested tool calls and returns budget-checked results.
    Extracted from LLMRepl._execute_tools + _get_tool_results (2026-12-02,
    Step 4; verbatim backup in methods_backup.py).

    Design:
    - `state` is duck-typed: needs tool_registry / api / _state_lock only.
    - `ui_post(msg_or_rich_object)` is the only UI touch point, so this class
      is testable with `sink=[].append`.

    Error handling:
    - Every tool call yields a ToolCallResult; failures become error-envelope
      content instead of raising (a dead tool shouldn't kill the send loop).
    """

    TOOL_STATE_LOCK = threading.RLock()

    def __init__(self, state, ui_post: Callable[[Any], None]):
        self.state = state
        self.ui_post = ui_post
        self._tool_logger = None  # lazy: same rate-limit concern as the original global
        self.compressor = Compressor(state) # lazy: compressor is a stateful object, so we create it once per ToolRunner

    def _parse_content(self, result) -> str :
        if isinstance(result, BackgroundProcess):
            return "Result took too long, running in background; Status updates, automatic."
        else:
            return result if isinstance(result, str) else str(result)

    def execute_tools(self, tool_calls: List[Any]) -> List[ToolCallResult]:
        tr = self.state.tool_registry

        results: List[ToolCallResult] = []
        self.ui_post(
            f"[bold blue][*] Model requested {len(tool_calls)} tool call(s).[/bold blue]")

        for tc in tool_calls:
            result = None
            content = ""
            name = getattr(tc.function, "name", "")
            args = {"state":"function args not loaded"}
            try:
                logger.debug(
                    "Tool arguments: name=%s length=%d raw=%r",
                    tc.function.name,
                    len(tc.function.arguments or ""),
                    tc.function.arguments,
                )
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except JSONDecodeError as ex:
                    args = repair_json(tc.function.arguments or "", return_objects=True)
                    if not isinstance(args, dict):
                        raise ValueError(f"Unrepairable args: {(tc.function.arguments or '')[:120]!r}")
                    logger.warning("Repaired truncated tool args for %s (tail=%r)",
                        name, (tc.function.arguments or "")[-60:])

                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must be a JSON object.")

                preview = str(args)
    

                # I KNOW THIS IS OLD BUT WHAT IN THE HARDCODED FUCKERY
                if len(preview) > 200:
                    preview = preview[:200] + "..."

                logger.info("Executing tool %s with %s", name, preview)
                logger.debug("full args: %s", args)

                tool_output_lines = self.state.config.get("tool_output_lines")
                # NO YOU FUCKING IDIOT I am so incredibly angry right now. 
                if tool_output_lines is not None and len(preview) > tool_output_lines:
                    preview = preview[:tool_output_lines] + "..."
                self.ui_post(f"  [blue]tool:[/blue] {name}({preview})")
                # result = tr.execute(name, **args)
                backgroundproc:BackgroundProcess = run_in_background(tr.execute)(name, **args)
                try:
                    result = backgroundproc.wait(timeout=float(int(TOOL_TIMEOUT)))
                except Exception as ex:
                    logger.warning("ToolRunner: Timeout, returning handle")
                    result = backgroundproc

                if result is None:
                    result = "Error: tool returned no result (None)."

                content = self._parse_content(result)
                # Limit tool output lines if configured <-- DUNCE LLM 
                # NO YOU _FUCKI_NG_ IDIOT.  THAT IS UI PRESENTATION LIMIT
                preview_content = str(content) # THERE WE GO: BARE MINIMUM, DO NOT MUTATE HERE YOU !#¤%
                tool_output_lines = self.state.config.get("tool_output_lines")
                if tool_output_lines is not None:
                    lines = content.split("\n")
                    if len(lines) > tool_output_lines:

                        preview_content = "\n".join(lines[:tool_output_lines]) + "\n..."
                # WHAT? 
                if len(preview_content) > 160:
                    preview_content = "\n" + preview_content
                response_str = f"  [green]result:[/green] {preview_content}"
                panel = Panel(response_str, box = box.SIMPLE_HEAVY,
                                    border_style="none", padding=(0, 1, 2, 1))
                self.ui_post(panel)

            except Exception as e:
                logger.exception("Tool %s failed", name)
                content = (f"Error executing tool {name} with args {args}: {e}"
                           f"Parameters: \n{tr.get_parameter_help(name)}"
                           )

            # Always return a result, including for malformed arguments and errors.
            results.append(ToolCallResult(tool_call_id=tc.id, name=name, content=content, result=result))

        return results

    def get_tool_results(self, tool_calls) -> Optional[List[ToolCallResult]]:
        from pprint import pformat
        if not self.state.api:
            logger.error("called _get_tool_results without api!")
            return []
        max_tool_result_tokens = int(self.state.api.usage.remaining_context_tokens * 0.6)

        tool_results = self.execute_tools(tool_calls)
        if not tool_results:
            logger.info("Tool call returned no results")
            return None
        with self.state._state_lock, ToolRunner.TOOL_STATE_LOCK:
            if not self._tool_logger:
                self._tool_logger = setup_logging("ReplToolLogger", level="WARNING")
            _id =  f"#{secrets.token_hex(8)}"
            # We already have the full tool result stored; no need to do it specially in compressor
            self._tool_logger.info("Tool results: %s\n%s", _id, pformat([t for t in tool_results]))
            result_length = estimate_tokens(tool_results)
            if  result_length> max_tool_result_tokens:
                compressor = self.compressor
                tool_results = compressor.truncate_tool_results(
                    _id,
                    tool_results,
                    max_tool_result_tokens,
                    self._tool_logger
                    )

        return tool_results
