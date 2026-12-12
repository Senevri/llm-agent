# HANDOFF — llm-agent project overview
Forward this one file to a new LLM session instead of re-orienting from scratch.

## What this project is
A Python LLM-agent framework + interactive REPL ("llm-agent") talking to
OpenAI-compatible APIs (Ollama, llama.cpp, aihorde, mistral).
Repo root: E:\docker\llm-agent (Windows host; sandboxed via podman compose).

## How it is launched
- start-repl.bat  -> runs agent\llm_repl.py with the repo .venv python
- Headless agent: python agent/run_agent.py --backend <name> [--role agent ...]
- Sandbox: run.bat / compose.yaml (podman, ./workspace:/workspace, host net)

## Directory map (repo root = E:\docker\llm-agent)
- agent\            — the package: REPL, chat loop, endpoints, tools, logging
- agent\tools\      — tool implementations registered per backend
- agent\tests\      — pytest suite (fake-client fixtures in conftest.py)
- data\.skills\     — discovered agent skills
- workspace\        — NEXT SESSION: NOT relevant; holds agent_dev/ copies

## Module breakdown (agent\)
- llm_repl.py       — interactive REPL entry (start-repl.bat). Drives chat.py.
- chat.py           — REPL conversation loop; usage tracking at :135 (P1 applied).
- chat_helpers.py   — request_chat_completion(): routes via endpoint.completions,
                      raw-SDK fallback for mocked/bare-client callers.
- api_endpoint.py   — APIEndpoint.completions() (:77) + _maybe_continue hook (:103);
                      per-vendor endpoint subclasses (Ollama, OpenAI-compatible,
                      Anthropic, Gemini, AIHorde) live in this same file.
- backend.py        — backend.yaml loading; backend discoveries; --test path (:295).
- llm_taskrouter.py — TaskRouter (tool/skill routing). :122 call site MIGRATE pending.
- run_agent.py      — headless agent loop; records usage correctly (:366).
- compress.py       — context compaction; fast_llm_complete (:309) pending migration.
- custom_logger.py  — logging setup; DEBUG spam suppressed at WARNING level.

## Current state / open work (as of 2026-12-12, verified vs working tree)
- Completions migration: NEW interface = APIEndpoint.completions(client, *, messages,
  model, max_tokens, tools, ...) in api_endpoint.py. DONE: chat_helpers.py routes
  through it (verified, fake-client tests pass); AIHordeEndpoint override added.
  REMAINING call sites still on raw SDK (lines re-verified 2026-12-12):
  llm_taskrouter.py:122, run_agent.py:359, focused_agent.py:81,86,
  compress.py:309 (fast_llm_complete), backend.py:295.
  (No in-code markers; locations are in this file + memory only.)
- Token-counting drift: RESOLVED — P1-P3 all applied (in working tree, uncommitted):
  P1 = chat.py:135 hoists UsageTracker.record out of the tool_calls branch;
  P2 = llm_utils.py UsageTracker.record: p==0 fallback prefers FRESH
  estimate_tokens(messages) over stale last_prompt_tokens;
  P3 = chat.py trim_context() calls usage.refresh_estimate(self.messages).
- Edit-tool backup semantics (reworked, agent/tools/edit_tools.py):
  _save_backup(mem) (:557) = crash insurance ONLY. Writes the unsaved buffer
  to hidden .<name>.bak; does NOT call mem.save, does NOT clear _dirty, does
  NOT touch original_lines (diff/discard keep measuring vs real on-disk file).
  Backup name single-sourced via _backup_path(path) (:553), used by writer and
  by _save_file graduation-cleanup (:663). An orphan .<name>.bak beside a file
  = work that was never saved; check it before trusting edit_load_file output.
- Uncommitted edits pending commit: chat.py, chat_helpers.py, compress.py,
  llm_repl.py, llm_utils.py, prompt_generator.py, tools/edit_tools.py
  (last commit: db06ec5; HANDOFF edit adds the backup-semantics note above).
- Leave alone: run_gemini_agent.py, ad-hoc test_*.py probes, pipeline_agent_v3.py,
  workspace/ copies.
