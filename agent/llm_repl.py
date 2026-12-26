#!/usr/local/bin/python
import asyncio
import atexit
import json
import logging
import os
import platform
import queue
import secrets
import sys
import threading
import time
import yaml
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta, datetime
from functools import partial

from logging.handlers import RotatingFileHandler
from pathlib import Path
from pprint import pformat
from typing import Dict, Any, List, Callable, NamedTuple, Optional, Union, Tuple

# Local imports
from agent_dispatcher import OldAgentDispatcher, Status as AgentStatus
from background_util import run_in_background, BackgroundProcess
from command_dispatcher import CommandDispatcher, parse_command
from log_queue import LogQueueHandler, LogQueueListener
from loop_task import LoopTask, SimpleLoopTask, loop
from prompt_generator import PromptGenerator, find_prompt_dir
from slashcommands import load_commands,  load_config, save_config, Script
from user_profile_manager import UserProfileManager, ContextSnapshot
from compress import Compressor, TRIM_PCT
from job_manager import JobManager # Todo: useful but fix!
from md_profile_parser import LooseMarkdownParser

from uimessage import UIMessageQueue

#from requests.exceptions import HTTPError
from timeit import default_timer as timer

from chat import LLMChat


PROMPT_DIR = find_prompt_dir()

# --- Paths / environment discovery -------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
AGENT_DIR = Path(os.getenv("AGENT_DIR", SCRIPT_DIR))
PROFILE_PATH = Path(os.getenv("LLM_REPL_PROFILE_PATH", str(Path.cwd() / ".llm_user_profile_v2.json")))
LOG_FILE = Path(os.getenv("LLM_REPL_LOG_FILE", str(Path.cwd() / "llm_repl_v2.log")))

JOB_CLEANUP_INTERVAL = int(os.getenv("LLM_REPL_JOB_CLEANUP_INTERVAL", "3600"))



if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
# Make /agent importable, mirroring run_agent.py.
if AGENT_DIR not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from llm_utils import (
    size_bytes, estimate_tokens, normalize_messages, discover_candidate_dir,
    robust_json_extract, balanced_braces_extract, _role, Message, _relative_paths_helper,
    parse_profile_json_resilient
    )
from profileworker import ProfileWorker

def _load_dotenv(path: Path = AGENT_DIR / ".env") -> None:
    """Load simple KEY=VALUE env files without overriding existing vars."""
    try:
        if not path.exists():
            logger.info(f"Env file not found: {path}")
            return
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except Exception as e:  # pragma: no cover - startup diagnostics
        sys.stderr.write(f"Warning: failed to load env file {path}: {e}\n")


_load_dotenv()

# --- Setup Logging ------------------------------------------------------------

# --- Setup Logging (Unified & Thread-Safe) ------------------------------------
from custom_logger import setup_logging
from chat_helpers import request_chat_completion, MAX_CONTEXT_MESSAGES
from llm_taskrouter import TaskRouter

# 1. Initialize the robust wrapped logger (handles file + basic stream)
logger = setup_logging(
    "LLMReplV3", level="DEBUG" if os.getenv("DEBUG") else "WARNING",
    log_dir=Path.cwd() / "logs",
    colors=True,
    )
exc_logger = setup_logging("ExceptionLogger", level="ERROR")
setup_logging("UnifiedAgent", level="WARNING")


# 2. OPTIONAL BUT RECOMMENDED: Remove the standard StreamHandler to prevent
# duplicate console prints, since the Queue Listener will handle console output safely.
# List of loggers we want to make UI friendly
# Include "UnifiedAgent" (chat.py default logger) and "ChatHelpers", "Responses" (chat_helpers.py)
my_loggers = [logger,
              exc_logger,
              setup_logging("TaskRouter"),
              setup_logging("UnifiedAgent"),
              setup_logging("ChatHelpers"),
              setup_logging("Responses"),
              setup_logging("Backend"),
              # Add any that break gui
              ]

def _init_loggers(my_loggers):
    _log_fmt = None
    for _lg in my_loggers:
        for h in list(_lg.handlers):
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                _log_fmt = h.formatter
                _lg.removeHandler(h)
            elif isinstance(h, LogQueueHandler):
                _lg.removeHandler(h)

    if not _log_fmt:
        format_str = '%(asctime)s - %(levelname)s - %(name)s - %(message)s'
        _log_fmt = logging.Formatter(format_str)
    # 3. Add the thread-safe queue handler for console output (prevents prompt_toolkit garbling)
    _log_queue = queue.Queue()
    _log_handler = LogQueueHandler(_log_queue)
    _log_handler.setFormatter(_log_fmt)
    for _lg in my_loggers:
        _lg.addHandler(_log_handler)  # __getattr__ cleanly delegates this to the underlying logger

    # 4. Start the listener
    _log_listener = LogQueueListener(_log_queue, _log_fmt)
    try:
        _log_listener.start()
    except Exception as e:
        sys.stderr.write(f"Warning: could not start log listener: {e}\n")


    def _stop_log_listener() -> None:
        try:
            _log_listener.stop()
            _log_listener.join(timeout=2.0)
        except Exception as ex:
            sys.stderr.write(str(ex))

    return _stop_log_listener



_stop_log_listener = _init_loggers(my_loggers)



_active_repls = 0
_active_repls_lock = threading.Lock()

tool_logger=None


def get_gateway_ip() -> str:
    try:
        from get_ip import get_gateway_ip as _get_gateway_ip
        return _get_gateway_ip()
    except Exception as ex:
        exc_logger.info(ex, stack_info=True)
        return os.getenv("GATEWAY_IP", "127.0.0.1")

candidate_dir = discover_candidate_dir(Path(__file__).parent.parent, Path("tools"))
sys.path.insert(0, str(candidate_dir))

# --- Error hierarchy ---------------------------------------------------------------
class REPLError(Exception):
    """Base exception for LLMRepl V2."""
    pass


class APIError(REPLError):
    """Errors related to the LLM API."""
    pass


class ProfileError(REPLError):
    """Errors related to user profile management."""
    pass


class JobError(REPLError):
    """Errors related to background agent jobs."""
    pass


class StartupError(REPLError):
    """Errors occurring during REPL initialization."""
    pass

try:
    from tools.internet_tools import INTERNET_TOOL_MAP

except (ImportError, Exception) as e:
    logger.warning("Failed to import internet tools.\nError: %s", str(e))
    INTERNET_TOOL_MAP = {}
    INTERNET_TOOL_DEFINITION_MAP = {}
    def search_internet(query: str, max_results: int = 5) -> str:  # type: ignore
        return "Internet search is not available."
    def get_weather(location: str) -> str:  # type: ignore
        return "Weather lookup is not available."

try:
    from tools import WORKSPACE_DIR
    from tools.agent_tools import TOOL_MAP as BASE_TOOL_MAP, TOOL_DEFINITIONS as BASE_TOOL_SCHEMAS, create_jinja_tool_definition
except ImportError as e:
    logger.error(f"Failed to import agent tools: {e}")
    BASE_TOOL_MAP = {}
    BASE_TOOL_SCHEMAS = []
    raise StartupError(f"Failed to import agent tools {e}")
    # exit(1)

from skill_system.tool_registry import ToolRegistry, ToolCallResult
from skill_system.skills_manager import SkillsManager
from skill_system.integration import SKILLS_ROOT

DEFAULT_MODEL = os.getenv("LLM_REPL_MODEL", "")
DEFAULT_BASE_URL = os.getenv(
    "OPENAI_BASE_URL",
    os.getenv("LLM_BASE_URL", f"http://{get_gateway_ip()}:11434/v1"),
)
DEFAULT_API_KEY = os.getenv("LLM_REPL_API_KEY", "00000000")
DEFAULT_BACKEND = os.getenv("LLM_REPL_BACKEND", "ollama")

# --- Rich / prompt_toolkit with safe fallbacks -----------------------------------
try:
    from rich.console import Console
    from rich.markdown import Markdown
    from rich.panel import Panel
    from rich.table import Table
    from rich.rule import Rule
    from rich import box

    from urllib.parse import urlparse
    from prompt_toolkit.styles import Style


    TOOLBAR_STYLE = Style.from_dict({
        "bottom-toolbar":      "noreverse bg:default #5f8787",
        "bottom-toolbar.meta": "noreverse #585858",
        "bottom-toolbar.sep":  "noreverse #3a3a3a",
        "bottom-toolbar.loop": "noreverse #5fafaf",
        "bottom-toolbar.warn": "noreverse #d78700",
    })

except Exception as ex:
    exc_logger.info(ex, stack_info=True)
    logger.error("Failed to import rich")
    exit(1)

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.output import create_output
    from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
    #from prompt_toolkit.keybindings import KeyBindings
    # try to find history file
    possible_paths = [
        Path("/workspace"),
        Path.cwd(),
        Path(__file__).resolve().parent,
        Path("./workspace")
    ]
    for path in possible_paths:
        if path.exists():
            history_path = path / ".repl_history"
            break
    else:
        history_path = Path.cwd() / ".repl_history"
except Exception as ex:
    exc_logger.info(ex, stack_info=True)
    logger.error("Failed to import prompt_toolkit")
    prompt_session = None
    exit(1)

try:
    from prompt_toolkit.patch_stdout import patch_stdout
except ImportError:
    from contextlib import nullcontext as patch_stdout





# --- Main REPL --------------------------------------------------------------------
class LLMRepl:
    def __init__(self, profile_path: Path = PROFILE_PATH):

        global _active_repls
        self._state_lock = threading.RLock()
        self._jobs_lock = threading.RLock()
        self._compressor = None
        self._jobs = {}
        self._shutdown_done = False
        self._profile_path = Path(profile_path)
        self.backend=None
        self.loop_task=None
        self.taskrouter= None
        self.condensed_prompt = None
        self.current_role = "repl"
        self.tasks = {}
        self.max_context_messages = MAX_CONTEXT_MESSAGES
        self.current_bg_task = None
        self.config = {}
        self.model = None
        self.client = None
        self.last_message_time = None # todo, make a message class
        self.no_reply = False
        self.pending_user_inputs = queue.Queue()
        self.input_queue = queue.Queue()
        self._status = "ok"
        self.logger = logger
        self.ui_messages = UIMessageQueue()
        self.aliases = {}
        self.chat = LLMChat(self)

        with _active_repls_lock:
            _active_repls += 1

    @property
    def notools(self):
        return self.chat.notools

    @notools.setter
    def notools(self, value:bool):
        self.chat.notools = value

    @property
    def compressor(self):
        if not self._compressor:
            self._compressor = Compressor(
                self.api,  # <-- active chat backend (tracks usage & chat context_limit)
                self.max_context_messages,
                compress_threshold=round(TRIM_PCT),
                push_output = self.ui_messages.post
            )
        else:
            # Keep in sync if /backend or load_config swaps self.api
            self._compressor.api = self.api
        return self._compressor

    @property
    def agent_active(self):
        return self.chat.agent_active

    @agent_active.setter
    def agent_active(self, value):
        with self.chat._state_lock:
            self.chat.agent_active = value


    @property
    def status(self):
        return self._status

    @status.setter
    def status(self, value):
        self._status = value
        with self.chat._state_lock:
            self.chat.status = value

    @property
    def api(self):
        return self.chat.api

    @api.setter
    def api(self, api):
        self.chat.api = api

    # @property
    # def compressor(self):
    #     if not self._compressor:
    #         self._compressor = Compressor(
    #         self.taskrouter.get_task_backend("compress"),
    #         self.max_context_messages
    #         )

    #     return self._compressor


    def _init(
            self, repl_be=os.getenv("LLM_REPL_BASE_URL", "http://localhost"),
            port=os.getenv("LLM_REPL_PORT", 8080),
            model=None
            ):

        self.config["backend"] = os.getenv("LLM_REPL_BACKEND", repl_be)
        self.config["port"] = port

        # Tool output UI control
        self.config["tool_output_lines"] = os.getenv("LLM_TOOL_OUTPUT_LINES")


        try:
            # Note: llm_repl mutates self.api, self.client,
            # and self.model based on the loaded config.
            self.api = load_config(self, model=model)
        except Exception as e:
            logger.error(f"Failed to load config: {e}")
        try:
            self.client, discovered_model = self.api.get_client() # type: ignore
            self.model = discovered_model
        except Exception as e:
            logger.error(f"Failed to create OpenAI client: {e}")
            self.model = "(unknown)"

        # fallback values
        t_bke = self.api.name if self.api else None
        self.taskrouter = TaskRouter(t_bke, self.model)

        try:
            self.profile_manager = UserProfileManager(profile_path=self._profile_path)
        except Exception as e:
            raise StartupError(f"Failed to initialize user profile: {e}") from e


        try:
            self.prompt_gen = PromptGenerator(prompts_dir=str(PROMPT_DIR))
            self.current_role = "repl"
            self.prompt_gen.platform = platform.system().lower()
            self.base_system_prompt = self.prompt_gen.generate_prompt(self.current_role)
        except ImportError:
            prompt_gen = None

            self.base_system_prompt = "You are a helpful assistant. You have access to skills and tools"

        self.skills_manager = SkillsManager(SKILLS_ROOT)
        self.skills_manager.discover_skills()

        # with self._state_lock:
        #     self.system_prompt = self._build_system_prompt()
        #     self.messages = [{"role": "system", "content": self.system_prompt}]

        self.tool_registry = create_tool_registry(self)
        self.tool_schemas = self.tool_registry.get_all_schemas()
        # Tool pipeline collaborator (Steps 2-4 extraction); methods below are shims.


        with self._state_lock:
            self.system_prompt = self._build_system_prompt()
            self.messages: List[Dict[str, Any]] = [{"role": "system", "content": self.system_prompt}]

        self.profile_queue = queue.Queue()
        if self.config.get("use_profile", True):
            self.worker = ProfileWorker(self, self.profile_queue, time_threshold=10)
            self.worker.start()
        else:
            self.worker = None
        logger.set_console_level("WARNING")

        atexit.register(self.shutdown)

    def __enter__(self) -> "LLMRepl":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.shutdown()
        return False

    async def ui_loop(self):
        while not self._shutdown_done:
            for msg in self.ui_messages.drain():
                if msg.kind == "print":
                    self.ui_console.print(msg.content, style=msg.style, end=msg.end)
                if msg.kind == "rule":
                    self.ui_console.rule(msg.content, style=msg.style)
                if msg.kind == "logger": 
                    pass # Todo: get level, use that. 

            await asyncio.sleep(0.05)


    def _loop_remaining_safe(self):
        lt = getattr(self, "loop_task", None)
        if lt is None:
            return None
        try:
            if lt.ends_at is None or not lt.is_running():
                return None
            return str(lt.ends_at - datetime.now()).split(".")[0]
        except Exception as ex:
            exc_logger.info(ex, stack_info=True)
            return None

    # Thread safe?
    def post_content(self, msg, content):
        self._draw_end_rule(True)
        if self.config.get("show_reasoning", False):
            reasoning = ""
            _msg = dict(msg)
            if _reasoning:= _msg.get("reasoning_content", _msg.get("reasoning")):
                reasoning = _reasoning

                self.ui_messages.post(
                        Panel(
                            Markdown(f"{reasoning}"),
                            title="Assistant(Reasoning)", padding=(0,1,0,0), style="dim"))
        self.ui_messages.post(Panel(Markdown(content), title="Assistant", box=box.HORIZONTALS, padding=(0,1,0,0)))

    def _toolbar_fragments(self):
        try:
            f = self._status_fields()
            sep = ("class:bottom-toolbar.sep", " · ")
            out = [("class:bottom-toolbar", f["model"])]
            host = urlparse(f["base_url"]).netloc      # "(unset)" -> "" -> skipped
            if host:
                out += [sep, ("class:bottom-toolbar.meta", host)]
            ctx = f["n_ctx"]
            out += [sep, ("class:bottom-toolbar.meta", str(ctx))]
            cls = "class:bottom-toolbar.warn" if f["pct"] >= 80 else "class:bottom-toolbar"
            out += [sep, (cls, f"{f['pct']:.0f}%")]
            if self.agent_active:
                out.append(("class:bottom-toolbar.meta", "  👣"))
            remaining = self._loop_remaining_safe()
            if remaining:
                out.append(("class:bottom-toolbar.loop", f"  🔁 {remaining}"))
            return out
        except Exception as ex:
            # exc_logger.info(ex, stack_info=True)
            logger.debug("toolbar render failed", exc_info=True)
            return [("class:bottom-toolbar", "…")]

    def show(self):
        self.ui_messages.post(self.get_diagnostics())
        self.ui_messages.post(dir(self))

    def _check_profile_worker_health(self):
        if not self.worker or not self.worker.is_alive():
            if self.config.get("use_profile", True):
                logger.error("Profile worker thread is DEAD! Restarting...")
                self.worker = ProfileWorker(self, self.profile_queue, time_threshold=10)
                self.worker.start()
            else:
                self.worker = None

        queue_size = self.profile_queue.qsize()
        if queue_size > 10:
            logger.warning(f"Profile queue is backing up: {queue_size} items")

    def get_diagnostics(self):
        if self.api:
            usage = self.api.usage.summary()
        else:
            usage = "[red]API not initialized![/red]"
        return {
            "model": self.model,
            "messages": len(self.messages),
            "context_bytes": self.chat.check_all_context_use(self),
            "usage": usage,
        }

    def save_conversation_history(self, archive_prefix=""): # save_messages
        if not any(_role(msg) != "tool" for msg in self.messages[1:]):
            return
        with self._state_lock:
            logger.info("Saving conversation history...")
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            repl_archive = Path.cwd() / "repl_messages"
            if not repl_archive.exists():
                repl_archive.mkdir()
            path = repl_archive / f"{archive_prefix}repl_messages-{stamp}.yaml"
            logger.info("Saving to %s", path)
            with open(path, "w", encoding="utf-8") as f:
                # Leave off system prompt
                yaml.dump([msg for msg in self.messages[1:] if _role(msg) != "tool"], f)

    def shutdown(self) -> None:

        global _active_repls

        if self._shutdown_done:
            return
        self._shutdown_done = True
        _stop_log_listener()
        if not self.config.get("no_passover", False) == "true":
            try:
                self.messages.append(
                    {"role": "system", "content": "System is shutting down. Save memories, plans and notes NOW. "
                    "Create a gist file () to pass to the next run."}
                )
                # self._request_chat_completion(self.messages, tools=self.tool_schemas, tool_choice="auto", temperature=0.2)
                if not self.taskrouter:
                    self.taskrouter = TaskRouter(self.backend, self.model, self.ui_messages.post)
                self.taskrouter.create("memory", messages=self.messages, tools=self.tool_schemas, tool_choice="auto", temperature=0.2)
            except Exception as e:
                logger.error("Memory didn't work: %s", e)
        try:
            save_config(self)
        except Exception as e:
            logger.error(f"Error saving config: {e}")

        self.save_conversation_history()

        logger.info("Shutting down LLMRepl...")

        # Stop all jobs cleanly using the new dispatcher
        # if hasattr(self, 'dispatcher') and self.dispatcher:
        #     self.dispatcher.shutdown(stop_owned_jobs=True)

        if self.loop_task:
            self.loop_task.stop()
            if isinstance(self.loop_task, LoopTask):
                self.loop_task.cleanup()


        try:
            if self.worker:
                self.worker.stop()
                self.worker.join(timeout=5.0)
        except Exception as e:
            logger.error(f"Error stopping profile worker: {e}")

        try:
            self.profile_manager.save_profile()
        except Exception as e:
            logger.error(f"Error saving profile: {e}")

        with _active_repls_lock:
            _active_repls = max(0, _active_repls - 1)
            if _active_repls == 0:
                _stop_log_listener()


        # Save messages, ignore tools NOT IN PROFILE DUH tags:[save messages]

        logger.info("LLMRepl shutdown complete.")
    def _build_system_prompt(self) -> str:
        profile_str = ""
        if hasattr(self, "profile_manager"):
            profile_str = self.profile_manager.get_profile_string()


        sections = [
            self.base_system_prompt,
            "### User Profile\n"
            "What is known about the user; Use this to personalize responses:\n"
            f"{profile_str}",
        ]

        skills_summary = self.skills_manager.get_catalog_summary()
        if skills_summary:
            sections.append(
                "### Available Skills\n"
                "Use the discovered skill catalog to identify relevant capabilities, "
                "follow the applicable skill instructions.\n\n"
                f"{skills_summary}"
            )
        allowed_paths = self.tool_registry.get_allowed_paths()
        if allowed_paths:
            sections.append(
                "Allowed Paths. No access outside these paths + workspace\n"
               f"{allowed_paths}"
            )

        if self.api and self.client and sections:
            sections = self.compressor.compress_sections(sections)
        sections.append(f"workspace: {str(WORKSPACE_DIR)}")
        return "\n".join(sections)


    def _trim_context(
            self,
            force: bool = False,
            context_limit=None,
            context_target=None) -> None:
        # First, swapt prompt to tiny.
        self.current_role = "tiny_repl"
        with self._state_lock:
            snapshot = list(self.messages)
            anchor = len(snapshot)

        compressor = self.compressor

        context_limit = context_limit or self.api.context_limit
        if not context_limit:
            context_limit = 8192
        if not context_target:
            usage_pct=getattr(self.api.usage, "context_pct", 0.0) or 0.0

        else:
            context_target = min(context_target, self.api.usage.remaining_tpm)
            # Need a new percent.
            usage_pct = 100.0 * self.api.usage.last_prompt_tokens / context_target
            # context_target accounts for pending content so snapshot is NG.
            # usage_pct = 100.0 * estimate_tokens(snapshot) / context_target

        plan = compressor.plan(
            snapshot,
            usage_pct=usage_pct,
            chat_context_limit=context_limit,
            chat_backend=getattr(self.api, "backend", ""),
            force=force,
        )
        if plan.reason == "none" or not plan.compress:
            logger.debug("Trim: no action (%s)", plan.reason)
            return
        compressed = False
        summary = compressor.summarize(plan.compress)
        if not summary:
            logger.warning("Trim: summarizer returned no usable content; leaving intact")
            return
        compressed = True
        summary_msg = {
            "role": "assistant",
            "content": f"[History]: {summary}",
        }

        unused_tools = self.tool_registry.get_tool_call_counts_sorted()
        if unused_tools:
            max_count = unused_tools[0][1]
            threshold = max_count / 20
            for index, (tool_name, count) in enumerate(reversed(unused_tools)):
                if count == 0:
                    self.tool_registry.disable_tool(tool_name)
                    break
                original_index = len(unused_tools) - 1 - index
                if original_index < len(unused_tools) // 2 and count < threshold:
                    self.tool_registry.disable_tool(tool_name)

        # FIXED: Valid Python f-string syntax (was broken with nested quotes)
        disabled_tools_list = list(self.tool_registry._disabled_tools)
        t_content = (
            f"[Disabled tools]: {', '.join(disabled_tools_list)} "
            "re-enable by putting '/tool <tool_name>:enable ' in your response."
        )

        tool_message = {
            "role": "system",
            "content": t_content,
        }

        with self._state_lock:
            current = list(self.messages)
            new_tail = current[anchor:]

            # THE ONLY NECESSARY FIX:
            # Collect all valid tool_call_ids that survived in plan.keep or arrived in new_tail
            parent_tool_ids = set()
            for m in list(plan.keep) + new_tail:
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    for tc in m["tool_calls"]:
                        parent_tool_ids.add(tc["id"])

            # Drop any orphaned tool results that arrived while summarize() was running
            cleaned_tail = []
            for m in new_tail:
                if m.get("role") == "tool":
                    if m.get("tool_call_id") not in parent_tool_ids:
                        logger.warning("Trim: dropping orphaned tool result id=%s", m.get("tool_call_id"))
                        continue
                cleaned_tail.append(m)

            new_system_prompt_msg = Message("system", self._build_system_prompt()).to_dict()
            rebuilt = [new_system_prompt_msg, summary_msg, tool_message, *plan.keep, *cleaned_tail]

            self.messages = compressor._combine_contents_by_role(rebuilt)

        try:
            self.save_conversation_history()
        except Exception as e:
            logger.exception(f"Trim: failed to archive conversation history. Error: {e}")
        return compressed


    def _request_chat_completion(
            self,
            messages: List[Dict[str, Any]],
            tools=None,
            tool_choice=None,
            temperature=None,
            reasoning_effort=None,
            max_tokens=None
            ):
        # Shim: real implementation lives in chat_helpers.py (Step 3 of the
        # extraction plan). Contract preserved for shutdown/send_message/
        # _apply_profile_update/focused_agent call sites. Mistral client-side
        # rate-limit removed at extraction (rates handled by backend now).
        return request_chat_completion(
            self, messages, tools=tools, tool_choice=tool_choice,
            temperature=temperature, reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
        )

    # def _execute_tools(self, tool_calls: List[Any]) -> List[ToolCallResult]:
    #     # Shim: body moved to chat_helpers.ToolRunner.execute_tools
    #     # (Steps 2-4 extraction, 2026-12-02; verbatim backup in methods_backup.py)
    #     return self._tool_runner.execute_tools(tool_calls)


    # (dev_get_tool_results removed 2026-12-02: dead code; see methods_backup.py)



    def _start_background_send(self, user_input: str | Message | None) -> bool:
        if user_input:
            if isinstance(user_input, str):
            #self.messages.append(Message("user", user_input).to_dict())
                self.input_queue.put(Message("user", user_input))
            elif isinstance(user_input, Message) and user_input.content:
                self.input_queue.put(user_input)
            else:
                self.input_queue.put(user_input)
        if self._status == "stop":
            return False
        self.agent_active = True
        self.current_bg_task = run_in_background(self._send_message)()
        return True
#
    def _loop_status_text(self) -> str:
        if self.loop_task is None:
            return "[turquoise4]ᓚᘏᗢ[/turquoise4]"
        remaining = self.loop_task.get_remaining_time()   # now side-effect free
        return f"Loop: {remaining}" if remaining else "loop idle"

    def _toolbar_text(self) -> str:
        return f"{self.model} | {self.api.context_limit} | {self.backend}   {self._loop_status_text()}"

    def _draw_end_rule(self, newline=False):
        if newline:
            self.ui_messages.post("\n")
        self.ui_messages.post(self._loop_status_text(), kind="rule", style="green")
        self.no_reply = False        # keep this — it's the re-arm

    def collect_job_updates(self) -> str:
        """Collect output from running jobs and final results from completed jobs."""
        updates = []

        with self._jobs_lock:
            for job_id, tool_result in list(self._jobs.items()):
                proc = tool_result.result

                if proc.is_running:
                    output = proc.get_pending_output()
                else:
                    output = proc.stop()
                    del self._jobs[job_id]

                if output:
                    updates.append(f"#{job_id}:\n" + "\n".join(output))
                continue


        return "Updates from background processes:\n" + "\n---\n".join(updates)

    def _send_message(self):
        logger.info(f"Queue size before {self.input_queue.qsize()}")
        self.chat.send_message()
        logger.info(f"Queue size after {self.input_queue.qsize()}")

    # (_summarize_tool_output removed 2026-12-02: dead code; see methods_backup.py)

    def _enqueue_profile_snapshot(self, assistant_response: str) -> None:
        if not self.worker:
            logger.warning("No profileworker!")
            return
        user_input = ""
        for u in self.worker.profile_update:
            if isinstance(u, str):
                user_input += u + "\n"
            else:
                user_input += f"{u.role}:{u.content}\n"
        # Let's not enqueue an empty update
        if not user_input.strip():
            return
        with self._state_lock:
            history = list(self.messages)



        snapshot = ContextSnapshot(
            user_input=user_input,
            assistant_response=assistant_response,
            history=history,
            timestamp=time.time(),
            event_type="turn_complete",
        )
        self.profile_queue.put(snapshot)

    def _consolidate_profile(self) -> None:
        # test if consolidation is needed
        if not self.profile_manager.needs_consolidation():
            self.ui_messages.post("[faded]Profile already consolidated.[/faded]")
            return
        self.prompt_gen.reload_profiles()
        self._apply_profile_update("---", "---", prompt_profile="profile_consolidation")
        self.ui_messages.post("[faded]Profile consolidated.[/faded]")


    def ktcwf(self):
        self.messages = self.compressor.ktcwf(self.messages)

    # --- Job management -----------------------------------------------------------

    def _render_tool_list(self) -> str:
        return "\n".join(
            f"- `{s['function']['name']}` — {s['function']['description']}"
            for s in self.tool_schemas
    )



    def _load_commands(self) -> Tuple[Dict[str, Callable], Dict[str, Dict[str, Any]]]:
         commands, command_definitions = load_commands()
         # can modify commands here.

         return commands, command_definitions

    def _drain_pending_inputs(self) -> dict[str, Message] | None:
        """Pop everything queued so far and join into one input."""
        parts: list[str | Message] = []
        while True:
            try:
                parts.append(self.pending_user_inputs.get_nowait())

            except queue.Empty:
                break
        # Also pull any due Message objects from input_queue
        now = time.time()
        deferred = []
        while True:
            try:
                item = self.input_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, Message):
                if item.send_time is None or item.send_time <= now:
                    if item.content:
                        parts.append(item)
                else:
                    deferred.append(item)
        for item in deferred:
            self.input_queue.put(item)
        # SHUT. UP. I really should fix EFFIN DEBUGS SHOWING UP WHEN DEBUGLEVEL IS NOT DEBUG
        #logger.debug("drain: parts=%d deferred=%d types=%s", len(parts), len(deferred), [type(p).__name__ for p in parts])

        if not parts:
            return None

        outputs = {}
        for part in parts:
            if isinstance(part, str):
                _id = "user"
                part = Message("user", part)
            if isinstance(part, Message):
                _id = part.params.get("name", part.role)
            msg = outputs.get(_id, Message("user", "", params={"name": _id}))
            msg.content += "\n" + part.content
            if msg.content.strip():
                outputs[_id] = msg # Probably mutated but eh

        return outputs

    def _poll_background_tasks(self) -> None:
        """Non-blocking check for background send completion/output."""
        proc = self.current_bg_task
        if not proc:
            return

        for msg in proc.get_pending_output():
            self.ui_messages.post(f"[dim]⚙️  {msg}[/dim]")

        # IMPORTANT: is_running is a property, not a method.
        if proc.is_running:
            return

        self.current_bg_task = None
        self.agent_active = False

        if proc.error:
            self.ui_messages.post(f"[bold red]Background task failed: {proc.error}[/bold red]")
        else:
            self._on_send_done(proc.result)

        # If the user typed stuff while the model was busy, start the next turn now.
        try:
            next_inputs = self._drain_pending_inputs()
            if not next_inputs or next_inputs == "None":

                return
            self.ui_messages.post("[dim]Processing queued user input...[/dim]")

            self.ui_messages.post(f'[dim][i]"{"\n".join([f"{k}:{v.content}" for k,v in next_inputs.items()])}"[/i][/dim]')

            # Process all pending inputs: start first, queue rest
            first = True
            for m in next_inputs.values():
                if not m.content:
                    logger.warning(f"Message without content: {m}")
                    continue
                if first and not self.current_bg_task:
                    if self._start_background_send(m):
                        first = False
                else:
                    # Queue remaining inputs for next turn
                    self.pending_user_inputs.put(m)
            return
        except queue.Empty:
            pass

    async def _background_ui_pump(self) -> None:
        while not self._shutdown_done:
            self._check_profile_worker_health()
            self._poll_background_tasks()
            await asyncio.sleep(0.05)

    def _on_send_done(self, result):
        self.agent_active = False
        try:
            content = result
            # self.ui_messages.post(Panel(Markdown(content), title="Assistant"))
        except Exception as e:
            self.ui_messages.post(f"[bold red]API Error: {e}[/bold red]")
            diagnostics = self.get_diagnostics()
            self.ui_messages.post(Panel(Markdown(str(diagnostics)), title="Diagnostics"))

    def _process_command(self, command, args, params) -> Tuple[bool, Any]:
        logger.info(("COMMAND:", command, args, params))
        try:
            status = self.cmd_dispatcher.dispatch(command, args, params)
        except Exception as ex:
            # exc_logger.info(ex, stack_info=True)
            logger.exception("Failed to process command %s", command)
            return False, None
        if status is not None:
            # logger.info(f"Command status: {status}")
            if isinstance(status, LoopTask):
                self.loop_task = status
            if isinstance(status, Message):
                return True, status.to_dict()
            return True, status
        return False, None

    def _status_fields(self) -> dict:
        """Single source of truth for status display. Never raises, never mutates."""
        api    = getattr(self, "api", None)
        client = getattr(self, "client", None)
        n_ctx = getattr(api, "context_limit", None) or -1
        usage  = getattr(api, "usage", None)

        return {
            "model":    getattr(self, "model", None) or "(unknown)",
            "base_url": str(getattr(client, "base_url", "") or "(unset)"),
            "backend":  getattr(self, "backend", None) or "(unset)",
            "pct": getattr(usage, "context_pct", 0.0) or 0.0,
            "n_ctx": n_ctx
        }

    def get_input_prompt_prefix(self):

        #agent = "👣" if self.agent_active else ""
        #looptask= "🔁" if self.loop_task else ""
        #prefix = f"({agent}{looptask})"
        prefix=""
        if len(prefix) == 2: prefix=""
        return f"{prefix}User > "

    #User Promtp
    async def get_user_prompt(self, prompt_session):
        try:
            if not (self.loop_task and self.agent_active):
                _sb =  self._draw_statusbar()
                if _sb:
                    self.ui_console.print(_sb)

            input_prompt = self.get_input_prompt_prefix()
            if prompt_session is not None:
                # doesn't work
                user_input = await prompt_session.prompt_async(
                    input_prompt,
                    bottom_toolbar=self._toolbar_fragments,
                    style=TOOLBAR_STYLE,
                    refresh_interval=1

                )
                # Normalize
                user_input = user_input.encode(
                    "utf-16-le", errors="surrogatepass"
                ).decode("utf-16-le")
            else:
                # works
                user_input = input(input_prompt).strip()
            # Normalize
            #user_input = user_input.encode("utf-8", errors="replace").decode("utf-8")
            if user_input:
                self.user_messages.append(user_input)
        except EOFError:
            return None
        except KeyboardInterrupt:
            return "keyboard_interrupt"
        return user_input

    def _draw_statusbar(self, force=True):
        if self.no_reply and not force:
            return ""
        f = self._status_fields()
        self.no_reply = True
        return Rule(f"[turquoise4]{f['model']}|{f['base_url']}|{f['n_ctx']}|{f['backend']}[/turquoise4]")



    def run(self) -> None:
        asyncio.run(self._run())


    def process_slash_commands(self, user_input) -> Tuple[bool, Any]:
        def _is_command(command):
            return command in self.cmd_dispatcher.commands

        def _alias_script(alias):
            if isinstance(alias, Script):
                result = alias(self, args, params)
                if result:
                    self.ui_messages.post(result)
                return (True, result)
            return (False, None)

        if user_input.startswith("!"):
            try:
                result = self.cmd_dispatcher.dispatch("shell", [user_input[1:]], {})
                return True, result
            except:
                return False, user_input

        if user_input.startswith("/"):
            command, args, params, errors = parse_command(user_input) # type: ignore
            if _is_command(command):
                status, result = self._process_command(command, args, params)
                if not status and status != None:
                    logger.debug(f"No status, {status}, Result:{result}")
                    result = None
                return (True, result)
            elif command in self.aliases.keys():
                alias = self.aliases.get(command,"")
                is_alias, result = _alias_script(alias)
                if is_alias:
                    return (True, result)
                # Let's try to parse it as a final fallback:
                alias_cmd, args, params, errors = parse_command(f"/{alias}") # type: ignore
                logger.info(f"Alias: {command} = {alias_cmd} {args} {params}")
                if _is_command(alias_cmd):
                    status, result = self._process_command(alias_cmd, args, params)
                    if not status:
                        logger.error(f"proc_cmd No status: {result}")
                        result = None
                    return (status, result)
                self.ui_messages.post(f"Failed to process alias: {alias}")
            else:
                self.ui_messages.post(f"[bold red]Unknown command: {user_input}[/bold red]")
                return (True, None)
        return (False, None)

    # --- Fancy code, bite me. -------------------------------------------------

    def _do_stop(self):
        with self._state_lock:
            self._status = "stop"
            self.agent_active = False

        if self.loop_task:
            try:
                with self._state_lock:
                    self.loop_task.stop()
                    self.loop_task.cleanup()
            except Exception as e:
                logger.error("Error stopping loop task: %s", e)
                self.loop_task = None

        if self.current_bg_task:
            try:
                self.current_bg_task.stop()
            except Exception as e:
                logger.error("Error stopping background task: %s", e)
            self.current_bg_task = None

        self.ui_messages.post("[dim]Stopped active tasks.[/dim]")

    def _interrupt(self):
        raise KeyboardInterrupt("Interrupted by user")



    def break_on_special(self, user_input:str):
        breaks = {
            "quit": lambda : True,
            "keyboard_interrupt": self._interrupt,
            "stop": self._do_stop
        }

        if user_input in breaks:
            self._draw_end_rule()
            return breaks[user_input]()

    # --- //Bite me! -----------------------------------------------------------


    async def _run(self):
        try:
            ui_pump = None
            message_pump = None
            commands, command_definitions = self._load_commands()
            self.cmd_dispatcher = CommandDispatcher(self)
            self.cmd_dispatcher.load(commands, command_definitions)
            self.aliases = {}

            command_help = ",".join(
                f'[bold]/{k}[/bold] {v.get("help", "")}'
                for k, v in command_definitions.items()
                )
            try:
                base_url =self.client.base_url
            except Exception as ex:
                exc_logger.info(ex, stack_info=True)
                # No client or no base_url in client
                base_url = "(unset)"

            self.loop_task = None
            self.agent_active = False
            prompt_session = None
            if sys.stdin.isatty() and sys.stdout.isatty():
                prompt_session = PromptSession(
                    history=FileHistory(str(history_path)),
                    output=create_output(),
                    auto_suggest=AutoSuggestFromHistory(),
                    refresh_interval=1,)
            result = ""
            self.user_messages=[]
            # kb = KeyBindings()

            # @kb.add('c-space')
            # def _(event):
            #     " Initialize autocompletion, or select the next completion. "
            #     buff = event.app.current_buffer
            #     if buff.complete_state:
            #         buff.complete_next()
            #     else:
            #         buff.start_completion(select_first=False)



            with patch_stdout(True):
                # UI pump handles async tasks
                message_pump = asyncio.create_task(self.ui_loop())
                ui_pump = asyncio.create_task(self._background_ui_pump())

                self.ui_console = Console(
                    file=sys.stdout,
                    force_terminal=True,
                    color_system="auto",
                )
                console = self.ui_console

                console.rule("[bold green]LLM REPL Started (Profiled V2)[/bold green]")
                console.print(f"Model: [bold]{self.model}[/bold] | Base URL: [bold]{base_url}[/bold]")
                console.print(f"Commands: {command_help}")



                self.no_reply=False
                while True:
                    try:
                        # live update model
                        #self.no_reply = False

                        # Get User Input
                        user_input = ""

                        if not user_input and not self.agent_active:
                            try:
                                user_input = self.pending_user_inputs.get_nowait()
                                if user_input:
                                    console.print("[dim]Processing queued input...[/dim]")
                            except queue.Empty:
                                pass
                        # THE BELOW IS WRONG. WE ARE ASYNC: AGENT BEING ACTIVE DOES NOT PREVENT SENDING MESSAGES
                        # Only prompt for user input if agent is not active
                        if (not user_input or user_input in ("", "None")):
                            if user_input in ("None"):
                                logger.debug("It happened!")
                            self._status="run"
                            user_input = await self.get_user_prompt(prompt_session)
                            # logger.warning(user_input)
                            if self.break_on_special(user_input):
                                break
                        elif self.agent_active and not user_input:
                            # Agent is active but no user input - yield control to let background task run
                            # NOTE: NO we need to get the message into queue and do slashcommands. IDIOT. Mind,
                            # 'no user input' saves you here.
                            await asyncio.sleep(0.05)
                            continue

                        messages = self.user_messages
                        self.user_messages = []

                        if user_input in messages:
                            messages.remove(user_input)
                        for msg in messages:
                            if isinstance(msg, str):
                                user_input += msg


                        if not user_input.strip():
                            # Existing agent sessions are still active. Or not. Regardless
                            continue

                        # Got userinput, parse
                        status, result = self.process_slash_commands(user_input)
                        if status == True:
                            if result == "quit": # was slashcommand, do not pass go
                                raise KeyboardInterrupt("Quit command received")
                            if result is not None:
                                console.print("->")
                                console.print(result)
                            user_input = ""
                            continue


                        # Pass to LLM
                        #

                        if (self.api
                            and self.api.endpoint
                            and self.api.endpoint.is_active == False):
                                self.agent_active = False
                        if (not self.agent_active):
                            if self._start_background_send(user_input):
                                user_input = ""
                            else:
                                logger.warn("Did not send")
                        else:
                            # Getting false positive here
                            if user_input:
                                self.pending_user_inputs.put(user_input)
                            user_input = ""
                            console.print("[dim]Queued input; assistant is still processing.[/dim]")
                            # Ensure we don't get stuck - if agent_active but no bg task, reset
                            if self.current_bg_task is None:
                                logger.warning("agent_active=True but no current_bg_task, resetting")
                                self.agent_active = False
                                if self._start_background_send(user_input):
                                    user_input = ""
                                else:
                                    logger.warn("Did not send(2)")
                    except EOFError:
                        console.print("[bold red]Goodbye![/bold red]")
                        break
                    except KeyboardInterrupt as ke:
                        self.no_reply = False
                        if self.loop_task:
                            try:
                                with self._state_lock:
                                    self.loop_task.stop()
                                    self.loop_task.cleanup()
                                logger.warning("Loop task interrupted!")
                                continue
                            except Exception as e:
                                logger.error(f"Error stopping loop task: {e}")
                                self.loop_task = None
                            continue # avoid exit _once_
                        if self.agent_active and self.current_bg_task:
                            with self._state_lock:
                                self._status = "stop"
                                self.agent_active = False # Should I be doing this?
                            logger.warning("Interrupted by user")
                            with self._state_lock:
                                self.messages.append({"role": "user", "content": "stop"})
                            if self.current_bg_task:
                                self.current_bg_task.stop()
                                self.current_bg_task = None
                            console.print("[dim]Background task interrupted.[/dim]")
                            continue
                        console.print("\n[bold red]Goodbye![/bold red]")
                        break
                    except Exception as e:
                        self.agent_active = False
                        logger.exception(f"Unexpected error during REPL loop: {e}")
                        console.print(f"[bold red]Unexpected error: {e}[/bold red]")
                        self.no_reply = False
        finally:
            for task in (ui_pump, message_pump):
                if task:
                    task.cancel()

            for task in (ui_pump, message_pump):
                if task:
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    self.shutdown()
                    _stop_log_listener()

    def _apply_profile_update(
        self,
        user_input: str,
        assistant_response: str = "",
        prompt_profile: str = "profiler",
    ) -> None:
        profile_data = self.profile_manager.profile_data
        prompt = self.prompt_gen.generate_prompt(
            prompt_profile,
            profile_json=json.dumps(profile_data, indent=2),
            user_input=user_input,
            assistant_response=assistant_response,
        )
        self._run_profile_update(prompt, assistant_response)


    def _apply_profile_update_with_prompt(
        self,
        prompt: str,
        user_input: str = "",
        assistant_response: str = "",
    ) -> None:
        inserts = {
            "profile_json": json.dumps(self.profile_manager.profile_data, indent=2),
            "user_input": user_input,
            "assistant_response": assistant_response or "---",
        }
        for key, value in inserts.items():
            prompt = prompt.replace(f"<{key}>", value)

        self._run_profile_update(prompt, assistant_response)


    def _run_profile_update(self, prompt, assistant_response) -> None:
        if not prompt.strip():
            logger.error("Profile update prompt is empty after substitution!")
            return
        prompt = prompt

        try:
            prompt_size = estimate_tokens([prompt])
            if prompt_size > 1800:
                if assistant_response:
                    split = prompt.split(assistant_response)
                    prompt = f"{assistant_response[:200]}".join(split)
                else:
                    #dunno.
                    return


            messages = [{"role": "system", "content":
                    (
                        "You are a helpful assistant that outputs ONLY valid JSON representing the user profile. "
                    )},
                    {"role": "user", "content": prompt}]

            response = None
            if self.taskrouter:
                for i in range(3):
                    try:
                        response = self.taskrouter.create(
                            "profile_worker",
                            messages=messages,
                            temperature=0.1,
                            # reasoning_effort="none", # NOT HORDE COMPATIBLE
                            max_tokens=4096
                        )
                        break
                    except Exception as e:
                        logger.warning(f"Profile worker request failed (attempt {i+1}/3): {e}")
            if not response:
                response = self._request_chat_completion(
                    messages=messages,
                    # tools = [], # No tools
                    # tool_choice="auto",
                    temperature=0.1,
                    reasoning_effort="none",# NOT HORDE COMPATIBLE Update: Maybe fixed?
                    max_tokens=4096
                )

            content = response.choices[0].message.content

            # DEBUG: See what the LLM actually returned
            # logger.debug(f"LLM raw profile response: {content}...")

            # CHANGE HERE: to Markdwon.

            updated_json = None
            if content:
                #updated_json = robust_json_extract(content)
                updated_json = LooseMarkdownParser().parse(content)
            else:
                raise ValueError("No Content")

            if updated_json is None and self.backend != "mistral":
                # logger.debug(f"LLM raw profile response: {content}...")

                parsed = parse_profile_json_resilient(content, repair_fn=_repair_json_with_llm)
                if parsed is None:
                    logger.error("Profile worker returned unrecoverable JSON; keeping existing profile.")
                    logger.debug(f"Malformed profile content: Raw: \n {content}")
                    #raise ValueError("Profile worker returned invalid JSON.")
                    logger.warning("Duct taping...")
                    parsed ={}
                    parsed["user_profile"] = {
                        "category":"whoops",
                        "confidence": "low",
                        "statement": str(content)[:-240].encode("utf-8", errors="replace").decode("utf-8"),
                        "tags": ["profile_update_error"]
                    }

                # Unwrap {"user_profile": {...}} if the model wrapped it
                updated_json = parsed["user_profile"] if (
                    "user_profile" in parsed and isinstance(parsed["user_profile"], dict) and len(parsed) == 1
                ) else parsed

            with self._state_lock:
                self.profile_manager.set_profile_data(updated_json)
                self.system_prompt = self._build_system_prompt()
                if self.messages and _role(self.messages[0]) == "system":
                    self.messages[0] = {"role": "system", "content": self.system_prompt}
            logger.info("✅ User profile updated by worker.")

        except Exception as e:
            logger.exception(e)
            logger.error(f"Profile update failed: {e}")


def _repair_json_with_llm(broken_text: str) -> str:
    # Use a fast model with no reasoning/thinking overhead and explicit JSON-only instruction
    prompt = (
        "Fix the following truncated or malformed JSON into a single valid JSON object. "
        "Output ONLY raw JSON, no markdown fences, no commentary. Do not invent new content, only use provided content.\n\n"
        f"{broken_text[-6000:]}"  # tail usually shows where truncation/syntax broke
    )
    return fast_llm_complete(prompt, temperature=0.1, max_tokens=4096)


def fast_llm_complete(prompt:str, temperature:float, max_tokens:int) -> str:
    router = TaskRouter("mistral", "ministral-14b-2608")
    # client, model = backend.get_client()
    # if not client or not isinstance(client, OpenAI):
    #     return ""
    # logger.info(f"Completing with {backend.backend}/{model}")
    request = [
        {"role": "system", "content":
         "You are a helpful assistant that outputs ONLY valid JSON representing the user profile."
         ' Minimum IF content: Return a {"profile_entry": "<language from content>"}'
         },
        {"role": "user", "content": prompt}
    ]
    result = router.create("profile_repair",
                           messages=request,
                           temperature=temperature,
                           max_tokens=max_tokens)
    # result = client.chat.completions.create(
    #     messages=normalize_messages(request, "mistral"),
    #     model=model,
    #     temperature=temperature,
    #     max_tokens=max_tokens
    #     )
    return result.choices[0].message.content or ""




# --- Module-level tool helpers ----------------------------------------------------
# --- Unified skill/tool registry -----------------------------------------------

def tool_config_to_env(repl: LLMRepl) -> dict | None:
    conf = None
    # Load allowed paths from environment
    if not os.getenv("ALLOWED_PATHS"):
        # Load from yaml
        conf_path = Path.cwd() / "tool_config.yaml"
        if conf_path.is_file():
            with open(conf_path, "r", encoding="utf-8") as f:
                conf = yaml.safe_load(f) or {}
            if conf:
                allowed_paths = list(conf.get("allowed_paths", []))
                if allowed_paths:
                    allowed_paths = [str(Path(l).expanduser()) for l in allowed_paths]
                    os.environ["ALLOWED_PATHS"] = ",".join(allowed_paths)
            else:
                logger.warning(f"No allowed paths found in {conf_path}.")
        else:
            logger.warning(f"No tool_config.yaml found in {Path.cwd()}.")
            os.environ["ALLOWED_PATHS"] = str(Path.cwd().resolve())
            # Path(conf_path).touch() # Let's not, for now.
            conf = {}
    return conf

def create_tool_registry(repl: LLMRepl) -> ToolRegistry:
    """Build a per-REPL registry from existing tool definitions and callables."""

    # Load allowed paths from environment

    conf = tool_config_to_env(repl)

    registry = ToolRegistry()

    # The definitions in agent_tools are the source of truth for the
    # core, internet, tmux, and context tools.
    definitions = list(BASE_TOOL_SCHEMAS)

    _jobmgr = JobManager(repl)

    def kill_zombie(tool_call_id:str):
        """Stops a background tool call thread.
        Args:
            tool_call_id (str): id for the background call to stop
        """
        with repl._jobs_lock:
            tool_call = repl._jobs.get(tool_call_id, None)

        if tool_call is None:
            return f"ID {tool_call_id} not found in jobs: {list(repl._jobs.keys())}"

        result = tool_call.result.stop()
        return f"Final result: {str(result)}"



    def stop_loop():
        """You may stop the autonomous session using stop_loop
        when the task is complete or when a genuine blocker
        prevents further progress. Do not use it merely
        because you have completed a phase or have nothing
        immediately obvious to do."""
        task = repl.loop_task
        if task is None:
            return "No loop task running."
        task.stop()
        repl.loop_task = None
        return "Loop task stopped."


    # Bind REPL-specific functions to this instance.
    repl_functions = {
        # "dispatch_agent": _jobmgr._dispatch_agent_job,
        # "check_job": _jobmgr._check_job,
        # "list_jobs": _jobmgr._list_jobs,
        "stop_loop": stop_loop,
        "kill_zombie": kill_zombie
    }
    for tool_name, tool_fn in repl_functions.items():
        definitions.append(create_jinja_tool_definition(tool_fn, tool_name))

    if conf:
        if conf.get("enabled_tools"):
            definitions = [d for d in definitions if d.get("function", {}).get("name") in conf["enabled_tools"]]

    # Use the existing implementation map; the definitions supply schemas.
    implementations = dict(BASE_TOOL_MAP or {})
    implementations.update(INTERNET_TOOL_MAP or {})
    implementations.update(repl_functions)

    registered = set()

    assert len(definitions) > 0, "No tool definitions found for REPL registry."

    for definition in definitions:
        function_def = definition.get("function", {})
        name = function_def.get("name")

        if not name or name in registered:
            if name in registered:
                logger.warning("Duplicate tool definition ignored: %s", name)
            continue

        func = implementations.get(name)
        if func is None:
            logger.warning(
                "No implementation found for tool '%s'; skipping registration.",
                name,
            )
            continue

        registry.register(
            name=name,
            description=function_def.get("description", f"Tool {name}"),
            func=func,
            parameters=function_def.get("parameters", {}),
        )
        registered.add(name)
        registry.disable_tool("stop_loop")

    return registry


# --- Entry point ------------------------------------------------------------------
def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run LLM REPL")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--backend", default=DEFAULT_BACKEND, help="LLM backend to use")
    parser.add_argument("--port", default=9931, type=int, help="Port to use")
    args = parser.parse_args()

    if args.debug:
        logger.set_console_level("DEBUG")
        logger.debug("Debug logging enabled")

    try:
        repl = LLMRepl()
        repl._init(args.backend, args.port)
    except Exception as e:
        logger.exception("Failed to initialize REPL")
        try:
            logger.error(f"Failed to start REPL: {e}")
        except Exception as ex:
            exc_logger.info(ex, stack_info=True)
            sys.stderr.write(f"Failed to start REPL: {e}\n")
        return 1


    try:
        with repl:
            repl.run()
    except KeyboardInterrupt:
        repl.ui_console.print("\n[bold red]Goodbye![/bold red]")
    except EOFError:
        repl.ui_console.print("[bold red]Goodbye![/bold red]")
    except Exception as e:
        logger.exception(f"Fatal REPL error: {e}")
        try:
            repl.ui_console.print(f"[bold red]Fatal REPL error: {e}[/bold red]")
        except Exception as ex:
            exc_logger.info(ex, stack_info=True)
            sys.stderr.write(f"Fatal REPL error: {e}\n")
        return 1
    return 0

print(f"__name__ = {__name__!r}")
print(f"__file__ = {__file__!r}")


if __name__ == "__main__":
    import tools
    # logger.debug(BASE_TOOL_SCHEMAS)
    # logger.debug(BASE_TOOL_MAP)
    print("Starting...")
    raise SystemExit(main())
