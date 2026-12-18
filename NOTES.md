# HANDOFF — memory-tag pipeline + logging debugging (Dec 18, end of day)

## Repo state
- On branch **android** (HEAD 815d863 "that's broken at least"); tree otherwise clean
  (untracked: chat_origin_backup.py, uv.lock, this NOTES.md).
- My earlier edits on **android-working** are in stash@{0}
  ("wip on android-working before checkout") — that branch has the reactive
  _process_memories stub re-enabled in send_message.
- android branch = full memory pipeline in chat.py:_process_memories, but call site
  (chat.py:197-198) is commented out, so the pipeline is dead code. This is what we
  checked out to fix.
- ExPlanation searches: tags.py exists on android (git show android:agent/memory/tags.py);
  check_missing_memories lives in agent/memory/simple_persist.py as a SimpleMemory METHOD.
  main.py/old_profile2* files are incomplete junk — skip.

## Bugs found (diagnosed, NOT yet fixed)
1. chat.py:89 — `missing = check_missing_memories(messages)` → NameError.
   Fix: self.memories.check_missing_memories(messages).
2. chat.py forget path — `self.memories.forget(tag.id)` → AttributeError (Tag has
   only name/args/kwargs/value). Fix: tag.args.get("id"), like the remember path.
3. tags.py GEN/PARSE MISMATCH (the colon-reservation annoyance):
   TagUtility("<mem:") sets open_delim="<mem:", so generate("remember",...) emits
   "<mem:remember:id=...>...</mem:remember>" but parse extracts header up to first
   ":" → name="mem", expects "</mem>" → every tag silently dropped. Decide whether
   the reserved ":" belongs in open_delim handling or in name; then write a
   round-trip unit test before anything else.
4. test_memory.py (only on android, 244 lines) — run it once 1-3 are fixed.

## "Something is eating error messages" — findings so far
- Surest eater: ~30 silent `except Exception: pass` sites across agent/
  (chat.py:438, llm_utils.py x6, rich_memory.py x4, log_queue.py:34,
  memory/rich_memory.py, skills/profile_updater.py:37, cloud hooks, profileworker).
  The `_process_memories` caller likely dies inside one of these, hence no trace.
  Plan when fixing: wrap _process_memories body in try/except with
  logger.exception(...) + state.ui_messages.post so failures are visible.
- llm_repl.py console rewind (my main suspicion for file/logger weirdness):
  * llm_repl.py:116 my_loggers=[logger(LLMReplV3), setup_logging("TaskRouter")]
    — list built BEFORE chat.py LoggerWrap migration? Chat/messages/ui_messages are
    dynamizers created in REPL __init__ AFTER this list exists, so the queue-handler
    setup never covers them — they have a plain StreamHandler (console, level=its
    own) + their own FileHandler.
  * llm_repl.py:118-123 removes plain StreamHandlers from my_loggers only.
  * LLMReplV3 console default = WARNING (level="DEBUG" if os.getenv("DEBUG")).
    set_console_level updates the *console* handler.
  * llm_repl.py:145 `except Exception:` around listener start silently swallows ("logger print" too).
- llm_repl.py:152-156 debug print("Logger:"...) block still prints on startup
  (seen in the live run) — remove it.
- custom_logger: LoggerWrap console StreamHandler is ours, not lastResort.
  BUT lastResort handler exists: loggers used WITHOUT setup_logging
  e.g. logging.getLogger(__name__) in backends/base.py, tools/tools_*.py
  (very first tracebacks: "... base.eval_sandbox" ? check) will emit WARNING+
  to stderr raw, losing formatting — that's consistent with the sandbox/runclaw
  tracebacks seen in session. Also profileworker\'s (new logger) console level is
  set separately.
- Debug leftovers to remove: llm_repl.py startup print("Logger:"/"Handlers:") block;
  agent_dispatcher ProcessLookupError passes are fine, but llm_utils/chat broad
  `except Exception: pass` sites listed above must gain logger.exception calls.

## Disk / env check (done tonight)
- /data 84% used, 7.6G free - OK. logs/ only 21MB, so errors were never WRITTEN
  (pipeline commented out + bare-except swallowing), not lost to disk pressure.
- Termux home total 3.7G.

## Next steps, in order
1. Fix chat.py bugs #1/#2; decide the tag-name/colon scheme (#3); make tags.py LOUD:
   logger.debug on every skipped/malformed tag explaining why; never bare pass in
   memory processing.
2. Wrap the _process_memories call in try/except -> logger.exception + state.ui_messages
   post, so a memory glitch can't kill a turn silently.
3. Re-enable call site chat.py:197-198 on android once (1) works; then reconcile with
   the android-working stash (probably drop the stash stub in favour of the real fix).
4. Run agent/test_memory.py; also round-trip test generate->parse with TagUtility("<mem:").
5. Remove llm_repl.py startup print block. Consider one root-handler architecture so
   third-party/module loggers (logging.getLogger(__name__)) stop falling to lastResort.

## Design note (logger wiring)
- LoggerFactory.get_logger ignores level/log_dir kwargs if the name is already cached
  (first call wins silently) - worth a warning on clash.
