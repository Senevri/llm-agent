#!/usr/local/bin/python
from __future__ import annotations
import os
import time
import json
import yaml
import logging
import argparse
import platform
from pathlib import Path
from collections import Counter, deque
from typing import List, Dict, Any
from pprint import pformat

from openai import OpenAI
from dotenv import load_dotenv


# Import internal modules from /agent
import sys

# for path in "/agent", "/agent/skill_system":
#     if Path(path).exists() and path not in sys.path:
#         sys.path.append(path)

# Fix the import issue for skill_system internal imports
if Path(__file__).parent not in sys.path:
    sys.path.insert(0, str(Path(__file__).parent))

from openai_error_handling import classify_api_error, Action
from llm_utils import estimate_tokens, normalize_messages, UsageTracker
from custom_logger import setup_logging
from backend import LLMBackend, DRIVERS


# Skill System Integration
from skill_system.tool_registry import registry as tool_registry
from skill_system.skills_manager import SkillsManager
#
# Import legacy tools to register them into the new registry
from tools.agent_tools import (
    # read_file, read_file_lines, search_file, list_files,
    # write_file, append_file, tool_now, install_deb_package,
    # run_bash, INTERNET_TOOL_MAP, TMUX_TOOL_MAP, CONTEXT_TOOL_MAP,
    TOOL_DEFINITIONS, TOOL_MAP
)

from compress import Compressor

SCRIPT_DIR = Path(__file__).resolve().parent

from dotenv import load_dotenv

load_dotenv(SCRIPT_DIR / ".env")


def main(args):

    # logger.debug("Log Level set to DEBUG")
    # if args.log_level=="DEBUG":
    #     assert logger._logger.level == logging.DEBUG

    # logger = setup_logging(args.log_level, log_dir=Path(
    #     os.getenv("AGENT_LOG_DIR", "./log/")))
    global logger
    if args.project:
        logger.info(f"Project: {args.project}")
        config = Path.cwd() / "agent_config.yaml"
        if config.exists():
            with open(config, "r", encoding="utf-8") as f:
                config_data = yaml.safe_load(f)
            # if config_data.get("project") != args.project:
            #     logger.warning(f"Project mismatch: {config_data.get('project')} vs {args.project}")
            for key in ["role", "system_prompt", "user_prompt", "backend", "model", "port", "max_turns", "context_limit", "task"]:
                if key in config_data and not getattr(args, key):
                    setattr(args, key, config_data[key])


    # Initialize Skill System
    if args.notools:
        logger.info("Disabling tools")
    else:
        register_core_tools()
    if args.skills:
        logger.info(f"Loading skills from {args.skills}")
        SKILLS_ROOT = args.skills

    else:
        from skill_system.integration import SKILLS_ROOT

    logger.info(f"Registered tools: {tool_registry.list_tools()}")

    skills_summary = ""

    logger.info(SKILLS_ROOT)
    if SKILLS_ROOT:
        skills_mgr = SkillsManager(SKILLS_ROOT)
        skills_mgr.discover_skills()
        logger.info(f"Discovered skills: {list(skills_mgr.catalog.keys())}")
        skills_summary = skills_mgr.get_catalog_summary()

    api = LLMBackend(backend=args.backend)
    if args.model:
        logger.info(f"Looking for {args.model}")
        api.model = api.find_model(args.model)
        logger.info(api.model)

    if args.context_limit:
        api.update_context_limit(args.context_limit)

    try:
        if args.port and args.port != -1:
            logger.info(f"Using port override: {args.port}")
            api.port = int(args.port) or api.port
        client, default_model = api.get_client()
    except Exception as e:
        logger.error(f"Client initialization failed: {e}")
        return

    # Load Prompts
    try:
        current_role = args.role or "agent"
        prompt_gen = PromptGenerator(prompts_dir=str(PROMPT_DIR))
        prompt_gen.platform = platform.system().lower()
        assert prompt_gen
        if args.system_prompt == "" and prompt_gen:
            system_prompt = prompt_gen.generate_prompt(current_role)
            enabled_skills = prompt_gen.enabled_skills
            if not enabled_skills:
                SKILLS_ROOT = None
        elif args.system_prompt: # fallback to hardcoded prompts
            with open(args.system_prompt, "r", encoding="utf-8") as f:
                system_prompt = f.read()

        if args.user_prompt and not args.task:
            with open(args.user_prompt, "r", encoding="utf-8") as f:
                user_prompt = f.read()
        elif args.task:
            logger.info(f"Using task: {args.task}")
            user_prompt = args.task
        system_prompt = "\n\n".join([system_prompt, skills_summary]).strip()
    except FileNotFoundError as e:
        logger.error(f"Required prompt file missing: {e}")
        return

    allowed_paths = tool_registry.get_allowed_paths()
    if allowed_paths:
        system_prompt += (
            "### Allowed Paths\n"
            f"{allowed_paths}"
        )

    split_idx = system_prompt[:320].rfind("\n") or 320
    logger.info(f"Using system prompt: \n{system_prompt[:split_idx]}")
    logger.info(f"current role: {current_role}")



    # raise Exception("debug")

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt}
    ]

    sleep_time = 1 if api.name == "mistral" else 0

    if api.name == "mistral":
        assert api.endpoint
        assert os.getenv("MISTRAL_API_KEY")
        #print ("FUCKING SANITY SCHECK")
        #debugging
        logger.debug("Rate limited: {} endpoint limits: {}".format(
            api.usage.rate_limited(),
            api.endpoint.rate_limits
            ))
        logger.debug(api.usage.__repr__())
        assert api.usage.rate_limited()


    if args.test:
        logger.info("Test run mode enabled. Exiting...")
        exit(0)

    agent = LLMAgent(client, api, max_turns=args.max_turns, logger=logger, sleep_time=sleep_time)
    logger.info(f"--- Starting Agent Loop via {args.backend} ({api.model}) ---")
    messages = agent.run_turns(messages, sleep_time=sleep_time)
    with open("agent_messages.yaml", "w", encoding="utf-8") as f:
        yaml.dump(messages, f, default_flow_style=False, allow_unicode=True)
    logger.info("--- Agent Loop Complete ---")
    path = Path.cwd() / "agent_config.yaml"
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump({
            "project": args.project,
            "role": current_role,
            "system_prompt": args.system_prompt,
            "user_prompt": args.user_prompt,
            "task": args.task,
            "backend": args.backend,
            "model": api.model,
            "port": api.port,
            "max_turns": args.max_turns,
            "context_limit": args.context_limit,
        }, f, default_flow_style=False, allow_unicode=True)
    logger.info(f"Config saved to {path}")


# --- Tool Registration ---
def register_core_tools():
    """Registers the base tools into the ToolRegistry."""
    # Map tool definitions to their implementations
    for tool_def in TOOL_DEFINITIONS:
        name = tool_def["function"]["name"]
        func = TOOL_MAP.get(name)
        if func is None:
            logging.warning(f"No implementation found for tool '{name}'. Skipping registration.")
            continue

        if name not in tool_registry.list_tools():
            description = tool_def["function"].get("description", f"Tool {name}")
            parameters = tool_def["function"].get("parameters", {})
            tool_registry.register(name, description, func, parameters)
        else:
            logging.info(f"Tool '{name}' is already registered. Skipping.")

# --- Configuration Defaults ---
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_MAX_TURNS = 100
DEFAULT_CONTEXT_LIMIT = 100
MAX_CONTEXT_MESSAGES = int(os.getenv("AGENT_MAX_CONTEXT", "40"))

from datetime import datetime


if not os.getenv("ALLOWED_PATHS"):
    # Load from yaml
    conf_path = Path.cwd() / "tool_config.yaml"
    if conf_path.is_file():
        with open(conf_path, "r", encoding="utf-8") as f:
            conf = yaml.safe_load(f)
        print(conf) # NO LOGGER I HATE IT HERE
        # AND NO YOU DON'T GET TO REMOVE MY 'unprofessional' COMMENTS I OWN THIS CODEBASE.
        os.environ["ALLOWED_PATHS"] = ",".join(conf.get("allowed_paths",[]))
    else:
        os.environ["ALLOWED_PATHS"] = str(Path.cwd().resolve())
try:
    from prompt_generator import PromptGenerator, find_prompt_dir
    # Find prompt directory
    PROMPT_DIR = find_prompt_dir()

    prompt_gen = PromptGenerator(prompts_dir=str(PROMPT_DIR))
    prompt_gen.platform = platform.system().lower()
    current_role = "general"
except ImportError as e:
    logging.warning(f"Failed to import prompt_generator: {e}")
    prompt_gen = None


MAX_IDENTICAL_CALLS = 3
MAX_TOOL_CHARS = 12000

class LLMAgent:
    def __init__(self, client, api: LLMBackend, max_turns=DEFAULT_MAX_TURNS, logger=None, sleep_time=0):
        self.client = client
        self.api: LLMBackend = api
        self.max_turns = max_turns
        self.max_wait_time = 30
        self.sleep_time = sleep_time
        if not logger:
            self.logger = setup_logging("LLMAgent")
        else:
            self.logger = logger
        self.recent_calls = deque(maxlen=6)


    def run_turns(self, messages: list, **kwargs):
        kwargs.setdefault("max_turns", self.max_turns)
        kwargs.setdefault("sleep_time", self.sleep_time)
        return self._run_turns(self.client, self.api, messages, **kwargs)


    def check_tool_call(self, name, arguments):
        key = (name, json.dumps(arguments, sort_keys=True, ensure_ascii=False))
        self.recent_calls.append(key)
        if self.recent_calls.count(key) > MAX_IDENTICAL_CALLS:
            return (False,
                    f"Loop detected: {name} repeated with the same arguments. "
                    "Do not repeat this call. Use a different approach or answer "
                    "from the evidence already gathered.")
        return True, None


    def _run_turns(self,
            client, api, messages: list,
            max_turns: int = DEFAULT_MAX_TURNS, logger=None, sleep_time=0):
        """Run one user-facing assistant turn, executing safe tools as needed."""
        empty_streak = 0
        warning_sent = False

        logger = logger or self.logger
        rate_limit_counter = 0

        for turn in range(max_turns):
            if sleep_time > 0:
                time.sleep(sleep_time)

            assert isinstance(api.usage, UsageTracker)
            orig_len = len(messages)
            trim_result = self._trim_context(messages)
            messages = trim_result["messages"]
            removed = trim_result.get("removed_sections", [])
            if len(messages) != orig_len and removed:
                logger.info(f"compressed {len(removed)} section(s) of history")

            # Pre-emptive warning + forced trim, mirroring llm_repl.py:
            # at >=85% of the discovered window, ask the model to save its
            # state and force a compression so a single large tool result
            # does not push us over on the next request.
            if api.usage.last_prompt_tokens and api.usage.context_limit > 0:
                pct = api.usage.context_pct
                if pct >= 80.0 and not warning_sent:
                    messages.append({
                        "role": "system",
                        "content": (f"Warning: context usage at {pct:.0f}% "
                                    f"({api.usage.last_prompt_tokens}/"
                                    f"{api.usage.context_limit} tokens). "
                                    "Save important state and prepare to continue "
                                    "from a compressed history.")
                    })
                    warning_sent = True
                if pct >= 85.0:
                    logger.info("Pre-emptive forced trim at %.0f%% context", pct)
                    messages = self._trim_context(messages, force=True)["messages"]

            if (api.usage.rate_limited() and api.usage.remaining_tpm < estimate_tokens(messages)):
                # could use usage.remaining_rps
                start_time = time.time()
                while api.usage.remaining_tpm < estimate_tokens(messages):
                    if api.usage.remaining_rps < self.sleep_time:
                        logger.debug(f"Remaining TPM {api.usage.remaining_tpm} < spent tokens {estimate_tokens(messages)}")
                    logger.warning(f"Rate limited: sleeping for {self.sleep_time} seconds")
                    if rate_limit_counter >= self.sleep_time:
                        self.sleep_time = min(self.sleep_time + 1, self.max_wait_time)
                        rate_limit_counter = 0
                    else:
                        rate_limit_counter += 1
                    time.sleep(self.sleep_time)
                    if time.time() - start_time > self.max_wait_time:
                        continue


            tools=tool_registry.get_all_schemas()
            tool_choice="auto"
            logger.debug("tools(%s) count=%d names=%s",
                         tool_choice, len(tools), [s["function"]["name"] for s in tools]
                         )

            try:
                response = client.chat.completions.create(
                    model=api.model,
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice

                )
                api.usage.record(response.usage, turn=len(messages),
                                 messages=messages)
                logger.info(f"usage: {api.usage.summary()}")
            except KeyboardInterrupt:
                clarification = input("User: > ")
                if clarification in ("q", "quit", "exit"):
                    break
                messages.append({"role": "user", "content": str(clarification)})
                continue
            except Exception as e:
                err_str = str(e)
                # Context-window overflow: the previous trim was one step too
                # late (e.g. a large tool result landed after the 80% gate).
                # Recover by trimming and retrying, instead of aborting.
                if ("request exceeds the context window" in err_str
                        or "exceeds the available context size" in err_str
                        or "maximum context length" in err_str):
                    logger.warning(
                        "Context overflow (%s); forcing emergency trim", err_str[:120])
                    n_ctx = (getattr(e, "body", None) or {})
                    if isinstance(n_ctx, dict):
                        n_ctx = n_ctx.get("error", {}).get("n_ctx")
                    if n_ctx:
                        api.update_context_limit(int(n_ctx))
                    messages = self._trim_context(messages, force=True)["messages"]
                    if not warning_sent:
                        messages.append({
                            "role": "system",
                            "content": ("Conversation history compressed. "
                                        "Continue from the supplied historical summary.")
                        })
                    continue
                action, delay = classify_api_error(e)
                if action is Action.ABORT:
                    logger.error(f"Aborting on: {e}")
                    raise SystemExit(1)
                if action is Action.BACKOFF:
                    logger.debug(f"remaining_tpm={api.usage.remaining_tpm}; remaining_rps={api.usage.remaining_rps}")
                    sleep_time += 1 # increment sleep time
                logger.warning(f"{action.name} in {delay}s: {e}")
                time.sleep(delay)
                continue

            choice = response.choices[0]
            msg = choice.message
            finish_reason = choice.finish_reason

            if not msg.tool_calls and not msg.content:
                empty_streak += 1
                logger.warning(f"Empty response (finish_reason={finish_reason}, streak={empty_streak})")
                if empty_streak >= 4:
                    logger.error("Model stuck returning empty responses; aborting.")
                    break
                messages.append({
                    "role": "user",
                    "content": "Continue the task, or if it is complete, respond with your final summary."
                })
                continue

            empty_streak = 0
            messages.append(msg.model_dump(exclude_none=True))
            if msg.content:
                logger.info(msg.content)
            if msg.tool_calls:
                for tool_call in msg.tool_calls:
                    # TODO: refactor
                    func_name = tool_call.function.name
                    tool_args = None
                    try:
                        tool_args = json.loads(tool_call.function.arguments)
                        tool_check = self.check_tool_call(func_name, tool_args)
                        if tool_check[0] is False:
                            logger.error(tool_check[1])
                            result = tool_check[1]
                        else:
                            logger.debug(
                                "DISPATCH id=%s name=%s args=%r",
                                tool_call.id, func_name, tool_args
                            )
                            result = tool_registry.execute(func_name, **tool_args)

                        if result is None:
                            logger.error("Tool %s returned None", func_name)
                            result = "Error: tool returned no result (None)."
                        elif not isinstance(result, str):
                            result = str(result)
                        if len(result) > MAX_TOOL_CHARS:
                            result = (result[:MAX_TOOL_CHARS]
                                    + f"\n[truncated {len(result) - MAX_TOOL_CHARS} chars; "
                                    "use read_file_lines or search_file for specific ranges]")

                        logger.info("Tool %s output: %s...", func_name, result)

                    except Exception as e:
                        logger.debug("DEBUG: %s", tool_call.function.arguments)
                        logger.exception("Tool %s failed \n %s", func_name, pformat(tool_call.function.arguments))

                        result = f"Error executing tool {func_name}: {e}"

                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": func_name,
                        "content": result
                    })
                    func_name = ""

                # Mid-turn emergency trim: a tool result can push us past 90%
                # between the last successful request and the next one. Trim
                # now so the next request does not overflow (which would force
                # a much more expensive forced trim + retry on the error path).
                if api.usage.context_pct >= 90.0:
                    logger.warning(
                        "Emergency trim after tool calls (ctx=%s)",
                        api.usage.summary())
                    messages = self._trim_context(messages, force=True)["messages"]
                    if not warning_sent:
                        messages.append({
                            "role": "system",
                            "content": ("Conversation history compressed. "
                                        "Continue from the supplied historical summary.")
                        })

            elif msg.content:
                break
        else:
            logger.error("Max turns reached. Aborting.")
        return messages


    def _trim_context(self, messages, force: bool = False) -> dict[str, Any]:
        # First two messages are system and user; protect them verbatim.
        protected_count = 2
        snapshot = list(messages[protected_count:])

        compressor = Compressor(self.api, MAX_CONTEXT_MESSAGES)
        plan = compressor.plan(snapshot, force=force)
        logger.debug("Trim: plan: %s", str(plan)[:500])
        if plan.reason == "none" or not plan.compress:
            logger.debug("Trim: no action (%s)", plan.reason)
            return {"messages": messages, "removed_sections": []}

        summary = compressor.summarize(plan.compress)
        if not summary:
            logger.warning("Trim: summarizer returned no usable content; leaving intact")
            return {"messages": messages, "removed_sections": []}

        summary_msg = {
            "role": "assistant",
            "content": f"Historical context summary - not a new response: {summary}",
        }

        # compressor.plan() already returned the full tail in plan.keep
        # (it operates on `snapshot`, which is everything after the protected
        # prefix), so there is nothing left to splice in here.
        new_messages = [
            messages[0],
            messages[1],
            summary_msg,
            *plan.keep,
        ]

        return {
            "messages": new_messages,
            "removed_sections": plan.compress
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Unified LLM Agent with Skill System")
    parser.add_argument("--backend", choices=DRIVERS.keys(), required=True, help="LLM backend to use")
    parser.add_argument("--system-prompt", default="", help="Path to system prompt file")
    parser.add_argument("--user-prompt", default="user_prompt.md", help="Path to user prompt file")
    parser.add_argument("--model", default="", help="Override model name")
    parser.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS, help="Maximum agent turns")
    parser.add_argument("--context-limit", type=int, default=DEFAULT_CONTEXT_LIMIT, help="Context window limit")
    parser.add_argument("--log-level", default=os.getenv("AGENT_LOG_LEVEL", DEFAULT_LOG_LEVEL), help="Logging level")
    parser.add_argument("--role", default="agent", help="Role of the agent")
    parser.add_argument("--task", default=None, help="Task to perform")
    parser.add_argument("--port", default=None, type=int, help="port override for backend")
    parser.add_argument("--test", action="store_true", help="Run in test mode")
    parser.add_argument("--skills", default=None, help="Path to skills directory")
    parser.add_argument("--notools", action="store_true", help="Disable tools")
    parser.add_argument("--project", default=None, help="Project name")

    args = parser.parse_args()

    logger = setup_logging("RunAgent", prefix="", level=args.log_level, colors=True)
    main(args)
else:
    logger = setup_logging("LLM_Agent", prefix="", level=os.getenv("AGENT_LOG_LEVEL", DEFAULT_LOG_LEVEL))
