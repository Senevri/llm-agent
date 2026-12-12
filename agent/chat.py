import time
import threading
import os
from typing import Optional, List

from openai import OpenAI, APIConnectionError, APIError as AE, InternalServerError, BadRequestError
from openai_error_handling import classify_api_error, Action
from backend import LLMBackend, DRIVERS
from compress import Compressor, TRIM_PCT
from background_util import BackgroundProcess, run_in_background

from slashcommands import tools_command
from chat_helpers import request_chat_completion, ToolRunner, MAX_CONTEXT_MESSAGES, ToolCallResult
from llm_utils import Message, estimate_tokens, size_bytes, _role
from loop_task import SimpleLoopTask

import logging
from custom_logger import setup_logging

logger = setup_logging(level="DEBUG", colors=True)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)


from pprint import pformat


class REPLError(Exception):
    """Base exception for LLMRepl V2."""
    pass


class APIError(REPLError):
    """Errors related to the LLM API."""
    pass


class LLMChat:
    # NO SHUT UP

    def __init__(self, state):
        self.max_context_messages = MAX_CONTEXT_MESSAGES
        self._state_lock = threading.RLock()
        self.status="ok"
        self.state = state
        self.system_prompt = ""
        self.api:LLMBackend | None = None
        self._messages = []
        self.notools = False
        self.agent_active = False
        self._tool_runner = ToolRunner(state, state.ui_messages.post)

    @property
    def messages(self):
        if self.state:
            return self.state.messages
        return []

    @messages.setter
    def messages(self, value):
        if self.state:
            with self.state._state_lock:
                self.state.messages = value

    def check_all_context_use(self, state):

        messages_bytes = sum(
            size_bytes(msg)
            for msg in state.messages
        )
        # profile_bytes = sum(self.profile_manager.get_profile_string().encode("utf-8"))
        profile_bytes = 0 # included in system_prompt
        prompt_bytes = len(self.system_prompt.encode("utf-8"))
        total_bytes = messages_bytes + profile_bytes + prompt_bytes
        return total_bytes

    def _run_send_message(self, state):
        current_messages = list(self.messages)
        # Start timing the entire turn (includes tool calls and retries)
        start_time = time.time()
        warning_sent = False
        SEND_TIMEOUT = 60

        # Let's mark that the message was sent
        # self._draw_end_rule(True)
        use_bytes = self.check_all_context_use(self.state)
        state.ui_messages.post(f"\n[dim]Thinking...   ({use_bytes} bytes, {estimate_tokens(self.messages)} tokens)[/dim]")
        if self.status == "stop":
            state.current_bg_task.stop()
            state.ui_messages.post(f"[orange]Stopped[/orange]")
            self.agent_active = False
            return # No nead to return "stopped" string

        self.no_reply = False
        if self.api.usage.context_pct >= 80.0 and not warning_sent:
            # warn llm.
            try:
                warning = state.prompt_gen.generate_prompt(
                    "warning", {
                        "snippets": ["context_size_warning"]
                    },
                    context_pct=self.api.usage.context_pct,
                    remaining_tokens=self.api.usage.remaining_tokens
                    )
            except Exception as e:
                logger.error(f"Error generating prompt: {e}")
                raise e

            state.ui_messages.post(f"[dim]warning - {self.api.usage.summary()}[dim]", kind="rule")
            current_messages.append({"role": "system", "content": warning})
            warning_sent = True
        try:
            with state._jobs_lock:
                job_updates = state.collect_job_updates()
                if job_updates != "Updates from background processes:\n":
                    current_messages.append(Message("system", job_updates).to_dict())

            # json.dumps(self.tool_schemas) # defensive validation
            # TODO: Who owns tools and tool schemas?
            assert len(state.tool_schemas) > 0
            for msg in current_messages[-6:]:
                state.ui_messages.post(msg["role"], repr(msg.get("content", ""))[:100])
            with self._state_lock:
                next_input = state._drain_pending_inputs()
            if next_input:
                self.messages.append({"role": "user", "content": next_input})
                current_messages.append({"role": "user", "content": next_input})
                state.ui_messages.post(f'[dim][i]"{next_input}"[/i][/dim]')
                if state.worker:
                    state.worker.profile_update.append(next_input)


            self.agent_active = True

            response = request_chat_completion(state,
                current_messages,
                tools=state.tool_schemas or [],
                tool_choice="auto")

            msg = response.choices[0].message
            assistant_msg = msg.model_dump(exclude_none=True)
            state.message_logger.info(
                "Assistant: %s",
                assistant_msg
            )
            content = msg.content or ""
            if not msg.tool_calls:
                with self._state_lock:
                    self.messages.append(assistant_msg)

            if content:
                state.post_content(msg, content)
            else:
                state.ui_messages.post("[bold red]Assistant: (No response)[/bold red]")

            if msg.tool_calls:
                with self._state_lock:
                    self.messages.append(assistant_msg)
                current_messages.append(assistant_msg)
                self.api.usage.record(response.usage, turn=len(self.messages))
                state.ui_messages.post(f"[dim]{self.api.usage.summary()}[/dim]")

                tool_results = self._get_tool_results(msg.tool_calls)

                if not tool_results or len(tool_results) != len(msg.tool_calls):
                    raise RuntimeError(
                        f"Tool result mismatch: {len(msg.tool_calls)} calls, "
                        f"{len(tool_results)} results"
                    )

                # Pick any ongoing results and store in jobs.
                with state._jobs_lock:
                    for result in [{r.tool_call_id: r} for r in  tool_results if isinstance(r.result, BackgroundProcess)]:
                        state._jobs.update(result)

                with self._state_lock:
                    self.messages.extend(tool_results)
                current_messages.extend(tool_results)

                # Emergency trim if needed
                if self.api.usage.context_pct >= 90.0:
                    state._trim_context()
                    state.ui_messages.post(f"[darkred]Emergency Trim - {self.api.usage.summary()}[darkred]", kind="rule")
                    current_messages.append({"role": "system", "content": "Emergency trim context."})
                    with self._state_lock:
                        current_messages = list(self.messages)
                        current_messages.append({
                            "role": "system",
                            "content": "Conversation history compressed. "
                                    "Continue from the supplied historical summary."
                        })

                # Loop: call completion again with tool results
                elapsed = time.time() - start_time
                # return self._run_send_message(state)  # Recursive call to continue the loop
                # NO! Bad llm, no cookie. Looping is done by send_message, outside
                return msg.content or "UNKNOWN"


            # Calculate elapsed time
            elapsed = time.time() - start_time

            # Check for tool re-enable requests in assistant response
            # Pattern: /tool enable <tool_name> or /tool request <tool_name>
            if "/tool" in content:
                import re
                # Match /tool enable <name> or /tool request <name>
                tool_requests = re.findall(r'/tool\s+(?:enable|request)\s+(\w+)', content)
                if tool_requests:
                    for tool_name in tool_requests:
                        if state.tool_registry.enable_tool_if_not_banned(tool_name):
                            state.ui_messages.post(f"[green]Re-enabled tool on request: {tool_name}[/green]")
                            with self._state_lock:
                                self.messages.append({"role": "system", "content": f"{tool_name} enabled"})
                        else:
                            state.ui_messages.post(f"[red]Cannot re-enable '{tool_name}': tool is banned or not found[/red]")
                elif "/tool" in content and not tool_requests:
                    # Legacy: just "/tool" enables all
                    tools_command(state, "on")

            with state._state_lock:
                state.no_reply = False

            # Only print time if it exceeds 5 seconds
            if elapsed > 5.0:
                state.ui_messages.post(f"[dim]⏱️  Turn completed in {elapsed:.2f}s[/dim]")
                # self.redraw_prompt = True
                self.no_reply = False
                state._draw_statusbar()
            state._enqueue_profile_snapshot(content)
            self.agent_active = False
            return self.messages[-1].get("content") 
        except Exception as e:
            self.no_reply = False
            if "request exceeds the context window" in str(e):
                state._trim_context()
                state.ui_messages.post(f"[darkred]Emergency Trim - {self.api.usage.summary()}[darkred]", kind="rule", style="darkred")
                current_messages.append({"role": "system", "content": "Emergency trim context."})
                with self._state_lock:
                    current_messages = list(self.messages)
                    current_messages.append({
                        "role": "system",
                        "content": "Your conversation history has been compressed. "
                                "Continue from the supplied historical summary."
                    })
                return
            if isinstance(e, APIConnectionError):
                # if (e.request.status_code == 400
                #     and "Invalid value for 'tool choice'" in str(e)):
                #     logger.warning(f"Bad Request: {str(e)}")
                raise APIError(e)
            if isinstance(e, BadRequestError):
                if ("Invalid value for 'tool choice'" in str(e)):
                    logger.error(self.messages)
                #     logger.warning(f"Bad Request: {str(e)}")
                raise APIError(e)

            if isinstance(e, InternalServerError):
                return f"API Error: {e}"
            elapsed = time.time() - start_time
            if elapsed > SEND_TIMEOUT:
                self.agent_active = False
                raise APIError(f"Response timed out after {elapsed:.2f}s")
            if not self._handle_api_error(state, e):
                self.agent_active = False
                return f"API Error: {e}"

    def send_message(self, state):

        needs_trim = False
        with state._state_lock:
            if state.status == "stop":
                return "stopped"
            if self.api.usage.last_prompt_tokens >= self.api.context_limit * TRIM_PCT/100:
                needs_trim = True

            if state.worker:
                state.worker.profile_update = []

        if needs_trim:
            response = request_chat_completion(state,
                [Message("system", self.system_prompt).to_dict(),
                 Message("user", ("running low on context, update and compress memories and todos, "
                                "create a gist file, emergency trim at 90 percent context usage")).to_dict()],
                tools=None, tool_choice=None
                )

            state.ui_messages.post(response)
            state._trim_context()
        while isinstance(state.loop_task, SimpleLoopTask) or self.agent_active:
            if state.loop_task and not self.agent_active:
                next_input = state.loop_task.get_next_input() # KISS and stable
                if self.status=="stop":
                    state.loop_task.stop()
                    state.loop_task.cleanup()
                    state.ui_messages.post("[yellow]Loop halted: REPL is in 'stop' state.[/yellow]")
                elif not next_input:
                    # No next input.
                    state.loop_task.stop()
                    state.loop_task.cleanup()
                    state.ui_messages.post("[blue]Loop finished.[/blue]")
                    #User might have put something into input queue, let's not exit thoughtlessly
                    if state.input_queue.empty():
                        return
                else:
                    state.ui_messages.post(f"[green]Loop task: {next_input}[/green]")
                    with state._state_lock:
                        state.input_queue.put(Message("user", next_input).to_dict())


            #Feels wasteful to not return something
            result = self._run_send_message(state)
            if result and result.startswith("API Error"): break


    def _handle_api_error(self, state, e: Exception) -> bool:
        assert self.api
        with self._state_lock:
            if self.state.current_bg_task == None or self.status == "stop":
                return False

        try:
            action, delay = classify_api_error(e)
        except Exception:
            action, delay = Action.ABORT, 0.0
        if action in (Action.RETRY, Action.BACKOFF):
            logger.warning(f"API error {action}: {e}. Waiting {delay}s...")
            try:
                if (e.response.status_code == 500 # type: ignore
                    and "Failed to parse tool call arguments as JSON" in str(e)):

                    with state._state_lock:
                        state.notools = True
                        self.messages.append(
                            {"role": "system", "content": "disabled tool calls. re-enable with /tools"}
                            )
                        tools_command(self, "reload")
                time.sleep(delay)
            except KeyboardInterrupt:
                return False
            except Exception:
                pass
            return True
        logger.exception(f"Fatal API error: {e}")
        if "exceeds the available context size" in str(e):
            try:
                logger.debug(f"Messages: %d, %s", len(self.messages), [s for s in self.messages])
            except TypeError:
                logger.debug(f"Messages: %d, %s", len(self.messages), [str((s.get('role'), s.get('content'))) for s in self.messages])
            n_ctx = getattr(e, "body", {}).get("error", {}).get("n_ctx")
            if n_ctx:
                self.api.update_context_limit(n_ctx)
            else:
                new_limit = self.api.context_limit
                old_limit = self.api.context_limit
                if old_limit > 8192:
                    new_limit = int(self.api.context_limit / 1.1)
                    self.api.update_context_limit(int(new_limit))
                logger.warning(f"Failed to update context limit, reduced context from {old_limit} to {new_limit}.")
            state._trim_context(True)
            state._consolidate_profile()

        with self._state_lock:
            if self.messages and _role(self.messages[-1]) == "user":
                self.messages.pop()
        return False

    def compress_sections(self, sections):
        try:
            logger.debug((self.api.context_limit, len(sections)))
            if estimate_tokens(sections[:-1]) > self.api.context_limit:
                compressor = Compressor(self.api, self.max_context_messages)
                content = compressor.ai_compress(sections[1:-1], max_compressed_tokens=self.api.context_limit//2)

                if content:
                    sections = [content, sections[-1]]
                    logger.warning (f"condensed system prompt to {content}")
        except APIConnectionError:
            if self.api:
                logger.warning(f"{self.api.name}: {self.api.base_url} is not reachable")
            else:
                logger.warning("API is not reachable")
        except BadRequestError as e:
            if "max_context_length" in  str(e):
                logger.error("Could not compress; Compress model has too small a window.")
        except Exception as ex:
            logger.error(f"Fallback for exception: {ex}")
    def _get_tool_results(self, tool_calls) -> Optional[List[ToolCallResult]]:
        # Shim: body moved to chat_helpers.ToolRunner.get_tool_results
        return self._tool_runner.get_tool_results(tool_calls)
