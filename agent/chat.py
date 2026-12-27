import time
import json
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

from memory import SimpleMemory, Memory, Tag, TagUtility, generate_short_id

from chat_recovery_adapter import ChatCompletionRecoveryAdapter  
from tools.output_recovery import GenerationResponse, OutputRecovery


import logging
from custom_logger import setup_logging

logger = setup_logging(level="DEBUG", colors=True)
exc_logger = setup_logging("ExceptionLogger", level="ERROR")

from pathlib import Path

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
        self.message_logger = setup_logging("Messages", level="ERROR")
        self.state = state
        self.status = "initialized"
        self.system_prompt = ""
        self.api:LLMBackend | None = None
        self.notools = False
        self.agent_active = False
        self._tool_runner = ToolRunner(state, state.ui_messages.post)
        self.needs_trim = False
        self.warning_sent = False
        self.memories = SimpleMemory(state)
        # FIXME NOTE Prototyping....
        self.phases = []


    @property
    def messages(self):
        if self.state:
            return self.state.messages
        raise REPLError("no state! How was this initialized?")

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


    def _missing_memories(self, messages:list) -> Message | None:
        util = TagUtility()  # Underscore delimiter avoids colon in header parsing
        # Check for missing memories that should be re-injected
        missing = self.memories.check_missing_memories(messages)
        if missing: 
            logger.debug(f"Missing memories: {missing}")

        # Tag types we care about: remember, forget
        if missing:
            msg = Message("system", "Persisted memories:", origin="memory")
            for m in missing:
                mem_tag = util.generate(
                    "memory", value=m.content, id=m.id, tags=",".join(m.tags) if m.tags else ""
                )
                msg.content += mem_tag
            return msg
        return None


    def _process_memories(self, messages: list, append_missing=True):
        """Process memory tags in messages: inject missing memories, handle remember/forget tags."""
        util = TagUtility()  # Underscore delimiter avoids colon in header parsing
        out_msg = []
        tags = []

        try:
            # Find all memory tags in messages
            for message in messages:
                if isinstance(message, Message):
                    content = message.content
                    role = message.role
                else:
                    content = message.get("content")
                    role = message.get("role")

                if role == "system":
                    continue
                if content:
                    parsed_tags = util.parse(content)
                    tags.extend(parsed_tags)
            if tags: 
                logger.debug(f"Found tags: {tags}")

            for tag in tags:
                if tag.name == "ignore":
                    continue
                if tag.name == "remember":
                    if not tag.value:
                        logger.warning(f"Malformed remember tag? {tag}")
                        continue
                    # Use tag.args.get("id") since id is stored in args, not kwargs
                    mem_id = tag.args.get("id")
                    # Extract tags from tag args (comma-separated)
                    tags_str = tag.args.get("tags", "")
                    mem_tags = [t.strip() for t in tags_str.split(",") if t.strip()] if tags_str else []
                    # Only create if ID is provided and memory doesn't already exist
                    # NO YOU FUCKING IDIOT. WE GENERATE AN ID. IF THERE IS AN ID THEN THE MEMORY ALREADY EXISTS!!!!!!
                    # (above line can be amended once I cool down)
                    if mem_id:
                        # Check if memory with this ID already exists
                        mem = self.memories.find(mem_id)
                        if mem:
                            continue
                        # else, use it as custom id.
                    else:
                        mem = self.memories.find_by_content(tag.value)
                        if mem:
                            continue
                        mem_id = generate_short_id()
                        while self.memories.check_id_collision(mem_id):
                            mem_id = generate_short_id()
                        # ELSE WE FUCKING REMEMBER IT.

                    mem = Memory(id=mem_id, content=tag.value, tags=mem_tags)
                    self.memories.create(mem)
                    if mem and mem.content and mem.tags:
                        logger.debug(f"Created memory: {mem.id} = {mem.content[:50]}... (tags: {mem.tags})")
                    else:
                        logger.error(f"ERROR: {mem_id=}, {tag.value=}, {mem_tags=}")

                elif tag.name == "update":
                    mem_id = tag.args.get("id")
                    memory = self.memories.find(mem_id)
                    if memory:
                        if memory.content == tag.value:
                            continue
                        # Update content
                        memory.content = tag.value
                        # Update tags if provided
                        tags_str = tag.args.get("tags", "")
                        if tags_str:
                            mem_tags = [t.strip() for t in tags_str.split(",") if t.strip()]
                            memory.tags = mem_tags
                        self.memories.update(memory)
                        logger.debug(f"Updated memory: {mem_id} (tags: {memory.tags})")

                elif tag.name == "forget":
                    mem_id = tag.args.get("id")
                    if mem_id:
                        result = self.memories.forget(mem_id)
                        if result:
                            logger.debug(f"Forget memory: {mem_id}")
                        else:
                            logger.warning(f"Forget failed, memory not found: {mem_id}")
                    else:
                        logger.warning(f"Forget tag missing id: {tag}")
                else:
                    # NOT EVERY TAG IS MEMORY HAVE YOU HEARD OF HTML?
                    #logger.debug(f"Unknown memory tag type: {tag.name}")
                    pass

            # Remove processed memory tags from messages to prevent re-triggering
            # We rename them to innocuous tags instead of removing entirely to preserve context
            processed_tag_names = ["remember", "forget", "update"]
            for message in messages:
                if dict(message).get("role") == "system":
                    continue
                is_obj = False
                if isinstance(message, Message):
                    content = message.content
                    is_obj = True
                else:
                    content = message.get("content")

                if content:
                    # Rename processed tags to inert versions
                    new_content = util.rename_tags(content, {
                        "remember": "memory",
                        "forget": "forgetting",
                        "update": "memory"
                    })

                    if is_obj:
                        message.content = new_content
                    else:
                        message["content"] = new_content
            
            # memory check doesn't care about tags
            missing_memories = self._missing_memories(messages)

        except Exception as e:
            logger.exception(f"_process_memories failed: {e}", exc_info=True)
            # Don't let memory processing break the conversation
            # Return original messages on failure
            return messages
        if missing_memories:
            if not append_missing:
                return [missing_memories]
            if dict(messages[-1]).get("role") == "user":
                messages.insert(-1, missing_memories)
            else:
                messages.append(missing_memories)
            self.message_logger.info(missing_memories)
        return messages


    def _run_send_message(self, state, current_messages, start_time=time.time()):

        # Start timing the entire turn (includes tool calls and retries)
        SEND_TIMEOUT = 60

        # Let's mark that the message was sent
        use_bytes = self.check_all_context_use(self.state)
        state.ui_messages.post(
            f"\n[dim]Thinking...   ({use_bytes} bytes, {estimate_tokens(current_messages)} tokens)[/dim]")
        if state.status == "stop":
            state.ui_messages.post(f"[orange]Stopped[/orange]")
            self.agent_active = False
            return {"role": "system", "content": "Stopped"} # No nead to return "stopped" stringfor

        state.no_reply = False

        try:
            ## --- PRIMARY CHAT COMPLETION CALL --------------------------------
            response = request_chat_completion(state,
                current_messages,
                tools=state.tool_schemas or [],
                tool_choice="auto")

            self.api.usage.record(
                response.usage,
                turn=len(self.messages),
                messages=current_messages,
            )
            # Do NOT call refresh_estimate(current_messages) here — record() already has ground truth
            state.ui_messages.post(f"[dim]{self.api.usage.summary()}[/dim]")

            msg = response.choices[0].message
            choice = response.choices[0]
            content = msg.content or ""

            assistant_msg = msg.model_dump(exclude_none=True)

            self.message_logger.info(
                "Assistant: %s",
                assistant_msg
            )


            # Hook: recover truncated/malformed structured text before tool_calls or commit.
            reply_schema = getattr(self.state, "reply_schema", None)
            if reply_schema and not msg.tool_calls and (choice.finish_reason == "length" or content.lstrip().startswith("{")):
                adapter = ChatCompletionRecoveryAdapter(
                    self.state,
                    current_messages,
                    tools=self.state.tool_schemas or [],
                    tool_choice="auto",
                )
                gen_resp = GenerationResponse(
                    raw_text=content,
                    finish_reason=choice.finish_reason or "unknown",  # type: ignore[arg-type]
                    output_tokens=getattr(getattr(response, "usage", None), "completion_tokens", None),
                )
                rec = OutputRecovery(adapter).recover(gen_resp, reply_schema)
                if rec.status == "ok" and rec.value is not None:
                    content = json.dumps(rec.value)
                    msg.content = content



            if not msg.tool_calls:
                with self._state_lock:
                    self.messages.append(assistant_msg)

            # FUCK WHY IS IT N_EVER _UP TO DATE???
            msg_dict = dict(msg)
            if content or msg_dict.get("reasoning_content", msg_dict.get("reasoning")):
                state.post_content(msg, content)
            else:
                state.ui_messages.post("[bold red]Assistant: (No response)[/bold red]")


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
                            state.ui_messages.post(f"[red]Cannot re-enable '{tool_name}': tool is banned or not found[/red]", style="red")
                else:
                    # Legacy: just "/tool" enables all
                    tools_command(state, "on")


            # Correct logic for agentic activity: If reply, we are dune except if toolcalls.
            if msg.tool_calls:
                self.agent_active = True
                with self._state_lock:
                     # Do we actually want this? Should current_messages be optionally a throwaway?
                    self.messages.append(assistant_msg)
                current_messages.append(assistant_msg)

                tool_results = self._get_tool_results(msg.tool_calls)

                if not tool_results or len(tool_results) != len(msg.tool_calls):
                    errmsg = f"Tool result mismatch: {len(msg.tool_calls)} calls, "
                    if tool_results:
                        errmsg += f"{len(tool_results)} results"
                    raise RuntimeError(errmsg)

                # Pick any ongoing results and store in jobs.
                with state._jobs_lock:
                    for result in [{r.tool_call_id: r} for r in  tool_results if isinstance(r.result, BackgroundProcess)]:
                        state._jobs.update(result)

                with self._state_lock:
                    self.messages.extend(tool_results)

                # Loop: call completion again with tool results
                # return self._run_send_message(state)  # Recursive call to continue the loop
                # NO! Bad llm, no cookie. Looping is done by send_message, outside

                return {"start_time": start_time, "content": msg.content or "No result.", "role": msg.role}
            self.agent_active = False

            # Calculate elapsed time
            elapsed = time.time() - start_time


            with state._state_lock:
                state.no_reply = False

            # Only print time if it exceeds 5 seconds
            if elapsed > 5.0:
                state.ui_messages.post(f"[dim]⏱️  Turn completed in {elapsed:.2f}s[/dim]")
                # self.redraw_prompt = True
                state.no_reply = False
                state._draw_statusbar()

            state._enqueue_profile_snapshot(content)
            return dict(self.messages[-1])
        except KeyboardInterrupt:
            raise
        except Exception as e:

            state.no_reply = False
            self.agent_active = False  # Always reset agent_active on any exception
            if "request exceeds the context window" in str(e):
                self.trim_context(True)
                state.ui_messages.post(f"Emergency Trim - {self.api.usage.summary()}", kind="rule", style="darkred")
                current_messages.append({"role": "system", "content": "Emergency trim context."})
                with self._state_lock:
                    current_messages = list(self.messages)
                    current_messages.append({
                        "role": "system",
                        "content": "Your conversation history has been compressed. "
                                "Continue from the supplied historical summary."
                    })
                return {}
            if isinstance(e, APIConnectionError):
                # if (e.request.status_code == 400
                #     and "Invalid value for 'tool choice'" in str(e)):
                #     logger.warning(f"Bad Request: {str(e)}")
                logger.exception(e, exc_info=True)
                raise APIError(e)
            if isinstance(e, BadRequestError):
                if "Invalid value for 'tool choice'" in str(e):
                    logger.error(self.messages)
                #     logger.warning(f"Bad Request: {str(e)}")
                    raise APIError(e)
                if "does not fit max_context_length" in str(e):
                    pass # pass to handle_api_error

            if isinstance(e, InternalServerError):
                return {"content":f"API Error: {e}", "role":"system"}
            elapsed = time.time() - start_time
            if elapsed > SEND_TIMEOUT:
                raise APIError(f"Response timed out after {elapsed:.2f}s")
            if not self._handle_api_error(state, e):
                logger.exception(e, exc_info=True)
                #Fatal because NOT handled by final handler
                return {"content": f"Fatal API Error: {e}", "role": "system"}
                #
            #Handled
            return {"content":f"API Error: {e}", "role":"system"}



    def _handle_compress(self,  state, pending_tokens):
        endpoint = getattr(state.api, "endpoint", None)
        if not endpoint:
            return
        extra = endpoint.extra
        strategy = None
        target = None
        threshold = None
        if extra:
            compress_settings = {k:v for k, v in extra.items() if k.startswith("compress")}
            strategy = compress_settings.get("compress_strategy")
            threshold = compress_settings.get("compress_threshold", 100000)
            target = compress_settings.get("compress_target")

        # Implementing just this for now
        if strategy == "threshold":
            if not target or not threshold: 
                return 
            effective_target = int(target) - pending_tokens if target else None
            if estimate_tokens(state.messages) >= int(threshold):
                # TODO: Don't think this is really great here,
                return self.state._trim_context(
                    context_limit = threshold,
                    context_target=effective_target
                    )

    def _init_orch(self, new_messages):
        import yaml
        from llm_utils import normalize_messages
        #hm. might be worth in converting the msgqueue.
        insert = yaml.dump(normalize_messages(new_messages, provider=self.state.backend))
        prompt = self.state.prompt_gen.generate_prompt("orch_plan", insert=insert)
        self.phases = [
                Message("user", prompt),
                Message("user", "Now, execute the plan"), 
                Message("user", "Finally, create a report to hand over to the user or next implementer phase")
            ]
        return [Message("user", prompt)]
    


    def send_message(self):
        state = self.state
        with state._state_lock:
            if state.status == "stop":
                return "stopped"
            # Ground truth = the list we are about to send, measured NOW.
            # (last_prompt_tokens can be one bloated tool-chain behind.)

            if state.worker:
                state.worker.profile_update = []

        start_time = time.time()
        self.warning_sent = False

        while (
            isinstance(state.loop_task, SimpleLoopTask)
            or self.agent_active
            or not state.input_queue.empty()
            or self.phases
        ):
            with state._state_lock:
                self.api.usage.refresh_estimate(self.messages)
                if self.api.usage.last_prompt_tokens >= self.api.context_limit * TRIM_PCT/100:
                    self.needs_trim = True
                if state.status == "stop":
                    self.agent_active = False
                    break
            if self.needs_trim:
                self.trim_context()

            if state.loop_task and not self.agent_active:
                next_input = state.loop_task.get_next_input() # KISS and stable
                if state.status=="stop":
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
                        state.input_queue.put(Message("user", next_input))

            pending_input = []
            messages_to_persist = []

            # Warn in loop
            if self.api.usage.context_pct >= 80.0 and not self.warning_sent:
                # warn llm.
                try:
                    warning = state.prompt_gen.generate_prompt(
                        "warning", # ROLE NAME
                        { # PROMPT
                            "snippets": ["context_size_warning"]
                        },
                        context_pct=self.api.usage.context_pct,
                        remaining_tokens=self.api.usage.remaining_tokens
                        )
                except Exception as e:
                    logger.error(f"Error generating prompt: {e}", exc_info=True)
                    raise e

                state.ui_messages.post(f"[dim]warning - {self.api.usage.summary()}[/dim]", kind="rule")
                # TODO like just switch to Message objects? Normalize = no issue.
                warn_msg = {"role": "system", "content": warning}
                pending_input.append(warn_msg)
                messages_to_persist.append(warn_msg)
                self.warning_sent = True

            with state._jobs_lock:
                job_updates = state.collect_job_updates()
            if job_updates != "Updates from background processes:\n":
                # basic guard.
                if estimate_tokens([Message("user", job_updates)]) > state.api.context_limit:
                    Path("job_updates.dump.txt").resolve().write_text(
                        job_updates, encoding="utf-8", errors="replace")
                    job_updates = ("Job updates too long, truncated, full output dumped to job_updates.dump.txt: "
                                    + job_updates[-2000:])
                pending_input.append(Message("system", job_updates).to_dict())

            # json.dumps(self.tool_schemas) # dNoStateefensive validation
            # TODO: Who owns tools and tool schemas?
            assert len(state.tool_schemas) > 0
            # This seems like a debug of some sort
            # for msg in current_messages[-6:]:
            #     state.ui_messages.post(msg["role"], repr(msg.get("content", ""))[:100])
            message = None
            with self._state_lock:
                next_inputs = state._drain_pending_inputs()
            if next_inputs:
                if len(next_inputs) > 1: 
                       logger.debug(f"Next inputs???: {next_inputs}")
                for next_input in next_inputs.values():
                    if not isinstance(next_input, Message):
                        message = {"role": "user", "content": next_input}
                    else:
                        message = next_input.to_dict()
                    content = message.get("content", "")
                    if not content:
                        return {}

                    pending_input.append(message)
                    messages_to_persist.append(message)
                    state.ui_messages.post(f'[dim][i]"Sending: {content}"[/dim]')
                    self.message_logger.info(f"User      - {message}")
                    if state.worker:
                        state.worker.profile_update.append(next_input)

            # Pending input has to be kept intact
            with state._state_lock:
                current_messages = list(self.messages)
            if messages_to_persist:
                current_messages.extend(messages_to_persist) 

            # Current messages is not now behind state lock, which is useful.

            ## --- Memory check and insertion ----------------------------------
            token_delta = 0
            missing_memories = []
            try:
                # Memories may go over 'budget' but that's the cost of doing business.
                # Wait, I can try something...
                missing_memories = self._missing_memories(current_messages)

                # Slightly off but gonna be close enough.
                token_delta = estimate_tokens([missing_memories]) if missing_memories else 0

            except Exception as e:
                logger.exception(f"Memory processing failed, continuing without: {e}" , exc_info=True)
                state.ui_messages.post(f"[red]Memory processing error: {e}[/red]")
            self.agent_active = True

            ## --- Pre-compress to not trash token limits if any apply ---------

            did_compress = self._handle_compress(
                state,
                pending_tokens=estimate_tokens(pending_input) + token_delta
                )
            if state.current_role=="orch_test": 
                self._init_orch(messages_to_persist)
            with state._state_lock:
                    
                self.messages.extend(messages_to_persist) # Problem: Not compressing new messages. Might be as intended?
                self.messages = self._process_memories(self.messages)
                current_messages = list(self.messages)

            if not current_messages:
                logger.error("WHY AM I HERE JUST TO SUFFER?")
                import traceback
                traceback.print_stack()
                raise RuntimeError("Message history unexpectedly empty")


            #Feels wasteful to not return something

            result = None
            if not self.phases: 
                self.agent_active = True
                result = self._run_send_message(state, current_messages, start_time=start_time)
            else:
                phase_msgs = current_messages
                # Do not pop until all toolcalls of previous phase complete IE agent not active. /
                if not self.agent_active: 
                
                    phase_msgs += [self.phases.pop(0)]
                self.agent_active = True
                result = self._run_send_message(state, phase_msgs, start_time=start_time)
                    
            if result:
                start_time = result.get("start_time", time.time())
                if result.get("content", "").startswith("API Error"): break
            else:
                start_time = time.time()



    def _handle_api_error(self, state, e: Exception) -> bool:
        assert self.api
        with self._state_lock:
            if self.state.current_bg_task == None or state.status == "stop":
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
            except Exception as ex:
                exc_logger.info(ex, stack_info=True)
            return True

        if ("exceeds the available context size" in str(e)
            or "does not fit max_context_length" in str(e)):
            try:
                logger.debug(f"Messages: %d, %s", len(self.messages), [s for s in self.messages])
            except TypeError:
                logger.debug(f"Messages: %d, %s", len(self.messages), [str((s.get('role'), s.get('content'))) for s in self.messages])
            n_ctx = getattr(e, "body", {}).get("error", {}).get("n_ctx")
            if n_ctx:
                self.api.update_context_limit(n_ctx)
            else:
                new_limit = self.api.context_limit  # This seems silly
                old_limit = self.api.context_limit
                if old_limit > 8192:
                    new_limit = int(self.api.context_limit / 1.1)
                    self.api.update_context_limit(int(new_limit))
                logger.warning(f"Failed to update context limit, reduced context from {old_limit} to {new_limit}.")
            self.trim_context(True)
            state._consolidate_profile()

        # Why would you do that?
        # with self._state_lock:
        #     if self.messages and _role(self.messages[-1]) == "user":
        #         self.messages.pop() # WHY pop an user message?
        return False

    def _get_tool_results(self, tool_calls) -> Optional[List[ToolCallResult]]:
        # Shim: body moved to chat_helpers.ToolRunner.get_tool_results
        return self._tool_runner.get_tool_results(tool_calls)

    def trim_context(self, force=False):
        self.state._trim_context(force)
        # P3: state.messages was just rebuilt; refresh tracker so
        # context_pct / warnings act on post-trim reality, not stale numbers.
        self.api.usage.refresh_estimate(self.messages)
        self.needs_trim = False
        self.warning_sent = False
