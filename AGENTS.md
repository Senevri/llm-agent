# AGENTS.md — Architectural Guide for Agentic Development

This document captures the key architectural patterns, WIP implementations, and improvement opportunities in the LLM Agent codebase. It serves as a reference for future agentic development and maintenance.

## Documentation Index

| Document | Purpose | Audience |
|----------|---------|----------|
| **AGENTS.md** (this file) | Architecture, subsystems, patterns, improvement roadmap | Architects, maintainers |
| **ONBOARDING.md** | Environment setup, code reading order, testing, common pitfalls | New developers |
| **README.md** | Project overview, launch commands, CLI reference, quick start | All users |
| **agent/HANDOFF.md** | Current sprint state, open work, verified call sites, migration status | Architects, maintainers (session context) |
| **agent/tools/edit_tooling_roadmap.md** | Edit tool design philosophy, operations, safety, priorities | Tool developers |
| **agent/tools/TRACKING.md** | Tool migration status, migration pattern, testing checklist | Tool developers |
| **agent/system_prompt.md** | Sandbox environment facts, tool catalog, operating discipline | Agent operators |
| **agent/memory/README.md** | Memory system status, motivation | Memory system developers |

> **For architectural work:** Start with `agent/HANDOFF.md` for current sprint context, then use this document for subsystem details.

---

## Architecture Decision Records (ADR)

| ADR | Title | Status | Date |
|-----|-------|--------|------|
| ADR-001 | Duck-typed state objects over base classes | Accepted | 2026-12-16 |
| ADR-002 | Dependency injection for UI sinks, loggers, API clients | Accepted | 2026-12-16 |
| ADR-003 | Thread-safe logging via LogQueueHandler + LogQueueListener | Accepted | 2026-12-16 |
| ADR-004 | Lazy initialization for backends, compressors, registries | Accepted | 2026-12-16 |
| ADR-005 | LazyInitBackend for deferred backend initialization | Accepted | 2026-12-16 |
| ADR-006 | Pattern-based model discovery via fnmatch | Accepted | 2026-12-16 |
| ADR-007 | YAML config → driver defaults → auto-discovery fallback chain | Accepted | 2026-12-16 |
| ADR-008 | Dynamic Jinja tool generation from Python signatures | Accepted | 2026-12-16 |
| ADR-009 | Tool registry with argument coercion, path sandboxing, disable/ban | Accepted | 2026-12-16 |
| ADR-010 | TrimPlan algorithm preserving tool-call integrity | Accepted | 2026-12-16 |
| ADR-011 | Segmented compression with fallback chain (primary → mistral → truncate) | Accepted | 2026-12-16 |
| ADR-012 | Skills discovery via SKILL.md frontmatter scanning | Accepted | 2026-12-16 |
| ADR-013 | Background processing via run_in_background() + BackgroundProcess | Accepted | 2026-12-16 |
| ADR-014 | User profile consolidation via LLM in background thread | Accepted | 2026-12-16 |

> **To add an ADR:** Append to this table with the next number. Document the context, decision, and consequences in a separate `docs/adr/ADR-XXX.md` if the decision is complex.

---

## 1. Core Architecture Overview

### 1.1 Main Entry Points
- **`llm_repl.py`** — Primary REPL loop, orchestrates all subsystems
- **`run_agent.py`** — Alternative entry point for agent execution
- **`agent_dispatcher.py`** — Background job dispatching (legacy, being replaced)

### 1.2 Key Design Principles
- **Duck-typed state objects** — Components accept `state` objects with required attributes rather than base classes
- **Dependency injection** — UI sinks, loggers, and API clients passed as callables
- **Thread-safe logging** — `LogQueueHandler` + `LogQueueListener` prevents prompt_toolkit garbling
- **Lazy initialization** — Backends, compressors, and registries created on first use

### 1.3 Current Sprint Context
For the current state of work, open tasks, and verified call sites, see **`agent/HANDOFF.md`**. This file is updated each session and should be the first read when resuming architectural work.

---

## 2. TaskRouter — Multi-Backend Task Routing (WIP)

### 2.1 Current Implementation (`llm_taskrouter.py`)

```python
class TaskRouter:
    def __init__(self, primary_backend=None, primary_model=None, push_output=None):
        self.task_defaults = {
            "chat": LazyInitBackend(primary_backend, primary_model),
            "profile_repair": LazyInitBackend("mistral", ["ministral", "codestral"])
        }
        self.task_default_models = {
            "backends": ["koboldcpp", "llamacpp", "ollama"],
            "models": ["*lfm3*", "*qwen*[0-2]b*", "*ling-3*", ...]
        }
```

**Key Patterns:**
- **LazyInitBackend** — Defers backend initialization until first use
- **Pattern-based model discovery** — Uses `fnmatch` to find models matching patterns
- **Task-specific backends** — Different tasks (compress, profile_worker, profile_repair) can use different backends/models
- **Fallback chain** — YAML config → driver defaults → auto-discovery

### 2.2 WIP Areas (Marked in Code)
- `TASK_PREFS` YAML string (lines 13-18) — Intended for declarative task preferences
- `_discover_task_model()` — Hardcoded backend/model preferences
- No batch support yet (TODO at line 143)
- Vendor quirks handled in `create()` method rather than endpoint

### 2.3 Improvement Opportunities
1. **Declarative task routing** — Move `TASK_PREFS` to `backend.yaml` with proper schema
2. **Cost-aware routing** — Route based on token costs, latency, quality metrics
3. **Circuit breaker** — Track backend health, auto-failover
4. **Batch API support** — Implement `create_batch()` for parallel requests

---

## 3. YAML Backend Configuration (`backend.yaml` + `endpoint_config.py`)

### 3.1 Configuration Structure
```yaml
backends:
  - name: ollama
    type: ollama
    base_url: http://127.0.0.1:11434/v1
    port: 11434
    api_key: ollama
    ctx_size: 8192
    timeout: 120
  - name: openrouter
    type: openrouter
    base_url: https://openrouter.ai/api/v1
    api_key: ${OPENROUTER_API_KEY}
    ctx_size: 128000
    rate_limits:
      tokens_per_minute: 100000
      requests_per_second: 1
```

### 3.2 Key Classes (`endpoint_config.py`)
- **`BackendConfig`** — Dataclass with `with_overrides()` for CLI/TUI overrides
- **`ProxyConfig`** — Top-level config with `backends`, `routes`, `default`, `memory`
- **Environment variable expansion** — `${VAR}` syntax in YAML

### 3.3 Resolution Logic (`backend.py:155-192`)
```python
def _resolve_config(self, backend: str, overrides: dict) -> BackendConfig:
    # 1. Try YAML entry by name
    # 2. Try YAML entry by type (if exactly one match)
    # 3. Fall back to driver DEFAULTS + overrides only
```

### 3.4 WIP / Improvement Areas
- **Routes section** — Commented out (lines 96-103), intended for path-based routing
- **Default round-robin** — Commented out, for load balancing
- **No validation** — Schema validation for YAML would catch config errors early
- **Hot reload** — `LLMBackend.reload()` exists but not wired to file watchers

---

## 4. Dynamic Jinja Tool Generation (`jinja_tool_creator.py`)

### 4.1 Architecture
```python
def create_jinja_tool_definition(func, name=None, description=None, required_params=None):
    # 1. Extract signature via inspect
    # 2. Parse docstring for param descriptions (Google/NumPy/Sphinx)
    # 3. Convert Python type hints → JSON Schema
    # 4. Return OpenAI function-calling format
```

### 4.2 Type System Mapping (`python_type_to_json_schema`)
- Handles generics: `List[X]`, `Dict[K,V]`, `Optional[X]`, `Union`, `Literal`
- Maps `Path` → `{"type": "string", "format": "path"}`
- Falls back to `{"type": "object"}` for custom types

### 4.3 Usage in `agent_tools.py`
```python
jinja_auto = [
    create_jinja_tool_definition(t)
    for t in [create_tool, read_file, python_repl, run_bash, read_file_lines]
]
```

### 4.4 WIP / Improvement Areas
- **No async support** — All tools assumed synchronous
- **No streaming results** — Large outputs must fit in memory
- **Schema validation** — Uses `jsonschema.Draft202012Validator` at module load (lines 664-684)
- **CLI only** — No programmatic registration API for plugins

---

## 5. Tool Registry & Execution (`skill_system/tool_registry.py`)

### 5.1 Core Components
- **`Tool`** — Metadata + callable + JSON schema
- **`ToolRegistry`** — Registration, execution, policy enforcement
- **`ToolCallResult`** — Standardized result envelope with truncation

### 5.2 Key Features
- **Argument coercion** — `_coerce_to_type()` handles string→int, string→bool, etc.
- **Path sandboxing** — `resolve_allowed_path()` restricts file access
- **Disable/ban system** — Runtime tool control via env vars and API
- **Call counting** — Tracks usage for auto-disabling unused tools

### 5.3 Execution Flow (`chat_helpers.py:118-246`)
```python
class ToolRunner:
    def execute_tools(self, tool_calls):
        # 1. Parse args (with json_repair for truncated JSON)
        # 2. Run in background with timeout
        # 3. Return ToolCallResult (or BackgroundProcess handle)

    def get_tool_results(self, tool_calls):
        # 1. Execute tools
        # 2. Budget-check token usage
        # 3. Compress if over budget (via Compressor)
```

---

## 6. Context Compression (`compress.py`)

### 6.1 TrimPlan Algorithm
```python
def plan(self, messages, usage_pct, chat_context_limit, force=False):
    if not force and usage_pct < threshold:
        return TrimPlan(keep=all, compress=[], reason="none")

    # Budget-based split preserving tool-call integrity
    split = self._safe_split(messages, want_keep_count, budget)
    return TrimPlan(keep=messages[split:], compress=messages[:split], reason="usage")
```

### 6.2 Key Features
- **Tool-call integrity** — Never splits assistant+tool_result pairs
- **Segmented compression** — Large histories split into chunks, then consolidated
- **Fallback chain** — Primary → fast_llm_complete (mistral) → emergency truncation
- **Prompt-driven** — Uses `PromptGenerator` for compression prompts

### 6.3 WIP Areas
- `ktcwf()` — "Kill ToolCalls With Fire" removes tool_calls but keeps content
- `compress_sections()` — Compresses system prompt sections
- No streaming compression for very long contexts

---

## 7. Skills System (`skill_system/`)

### 7.1 Discovery & Loading
- **`SkillsManager.discover_skills()`** — Scans directories for `SKILL.md`
- **Frontmatter parsing** — YAML frontmatter with name, description, version, category, dependencies
- **Resource loading** — `get_skill_resource()` for skill-local files

### 7.2 Integration
- Skills injected into system prompt via `get_catalog_summary()`
- Skill instructions loaded on-demand via `get_skill_instructions()`

### 7.3 WIP / Gaps
- No skill versioning/dependency resolution
- Skill discovery is filesystem-based only (no registry API)
- **Memory subsystem**: XML-tag-based persistence (`<remember>`, `<forget:id=...>`, `<update:id=...>`) implemented in `chat.py:_process_memories()` and `memory/simple_persist.py` but not yet integrated into system prompt or agent initialization; `SimpleMemory.tags` field exists but unused

---

## 8. Memory Subsystem (NEW — XML Tag Pipeline)

### 8.1 Overview
The agent now supports a lightweight, tool-free memory persistence mechanism using XML-style tags embedded directly in message content. This allows the agent (or user) to create, update, and delete persistent memories without explicit tool calls.

### 8.2 Tag Syntax
| Tag | Purpose | Example |
|-----|---------|---------|
| `<remember>content</remember>` | Store a new memory | `<remember>User prefers dark mode</remember>` |
| `<forget:id=uuid>` | Delete a memory by ID | `<forget:id=550e8400-e29b-41d4-a716-446655440000>` |
| `<update:id=uuid>new content</update>` | Update existing memory | `<update:id=550e8400-e29b-41d4-a716-446655440000>User prefers light mode now</update>` |

### 8.3 Implementation
- **Parser**: `TagUtility` class in `chat.py` (underscore delimiter avoids colon conflicts in header parsing)
- **Processor**: `_process_memories(messages: list)` method in `ChatSession` class (line 89)
- **Storage**: `SimpleMemory` dataclass in `memory/simple_persist.py`
  - Fields: `id` (UUID), `content` (str), `tags: list[str]`, `created_at`, `updated_at`
- **Persistence**: JSON file at `data/memory/simple_memory.json`
- **Integration Points Needed**:
  1. System prompt documentation (so agent knows tags exist)
  2. Agent initialization wiring (`SimpleMemory` instance creation)
  3. Context injection (fetch relevant memories before LLM call)
  4. Tag-based relevance scoring (currently `tags` field unused)

### 8.4 Current Limitations
- Memories not auto-injected into conversation context
- No semantic search / tag-based retrieval implemented
- `tags` field on `SimpleMemory` defined but never populated or queried
- Directory `data/memory/` must exist for persistence to work

---

## 9. Improvement Opportunities (continued)
- Auto-saved to `repl_messages/repl_messages-{timestamp}.yaml`
- Excludes tool messages and system prompts

---

## 9. Background Processing (`background_util.py`)

### 9.1 `run_in_background()` Pattern
```python
bg = run_in_background(tr.execute)(name, **args)
result = bg.wait(timeout=TOOL_TIMEOUT)  # or returns BackgroundProcess handle
```

### 9.2 `BackgroundProcess` Features
- Thread-based with queue for output
- `get_pending_output()` for streaming
- `stop()` for cleanup
- Used for both tool execution and REPL message sending

---

## 10. Architectural Improvement Opportunities

### 10.1 High Priority

| Area | Issue | Proposed Solution |
|------|-------|-------------------|
| **TaskRouter** | Hardcoded preferences, no cost model | Move to YAML with cost/quality metrics; add circuit breaker |
| **Backend Config** | No validation, no hot reload | Add JSON Schema validation; add file watcher |
| **Tool System** | No async/streaming, no plugin API | Define async tool protocol; add entrypoint-based plugin discovery |
| **Compression** | No streaming, prompt-driven only | Add incremental summarization; support streaming LLMs |
| **Skills** | No dependency resolution, no versioning | Add semantic versioning; implement dependency graph |

### 10.2 Medium Priority

| Area | Issue | Proposed Solution |
|------|-------|-------------------|
| **Logging** | Multiple loggers, no structured output | Unified structured logging (JSONL); correlation IDs |
| **Configuration** | Scattered env vars, YAML, CLI args | Centralized config object with precedence: defaults < YAML < env < CLI |
| **Testing** | Limited integration tests | Add contract tests for ToolRegistry, TaskRouter, BackendConfig |
| **Error Handling** | Inconsistent error types | Define exception hierarchy; add error codes for programmatic handling |

### 10.3 Low Priority / Nice to Have

| Area | Idea |
|------|------|
| **Observability** | OpenTelemetry integration for traces/metrics |
| **Multi-tenancy** | Isolated REPL instances with shared backend pool |
| **Tool Marketplace** | Registry for community tools with signatures |
| **Prompt Versioning** | Git-backed prompt templates with rollback |

---

## 11. Key Files Quick Reference

| File | Purpose |
|------|---------|
| `llm_repl.py` | Main REPL loop, orchestrates all subsystems |
| `llm_taskrouter.py` | Task-to-backend routing (WIP) |
| `backend.py` | `LLMBackend` — YAML-driven backend management |
| `api_endpoint.py` | `APIEndpoint` subclasses per vendor |
| `endpoint_config.py` | `BackendConfig`, `ProxyConfig` dataclasses |
| `backend.yaml` | Declarative backend configuration |
| `jinja_tool_creator.py` | Dynamic tool schema generation from Python functions |
| `agent_tools.py` | Core tool implementations + schema assembly |
| `skill_system/tool_registry.py` | Tool registration, execution, policy |
| `skill_system/skills_manager.py` | Skill discovery and loading |
| `compress.py` | Context compression with TrimPlan |
| `chat_helpers.py` | Extracted chat completion + tool execution |
| `background_util.py` | `run_in_background`, `BackgroundProcess` |
| `user_profile_manager.py` | Profile persistence + consolidation |
| `memory/simple_persist.py` | Simple memory store |

---

## 12. Development Guidelines

### 12.1 Adding a New Backend
1. Add endpoint class in `api_endpoint.py` inheriting `APIEndpoint`
2. Register in `BACKEND_MAP` and `DRIVERS`
3. Add entry to `backend.yaml` with `type` matching driver key
4. Test with `python -m agent.backend --backend <name> --test`

### 12.2 Adding a New Tool
1. Implement function in appropriate `tools/*.py`
2. Add to `TOOL_MAP` in `agent_tools.py`
3. Generate schema via `create_jinja_tool_definition()` (auto or manual)
4. Add to `TOOL_DEFINITIONS` build chain
5. Run schema validation (module load does this automatically)

### 12.3 Adding a New Task Type for TaskRouter
1. Add entry to `task_defaults` in `TaskRouter.__init__`
2. Add model preferences to `task_default_models`
3. (Future) Add to `TASK_PREFS` YAML in `backend.yaml`

### 12.4 Modifying Compression Behavior
- Adjust `TRIM_PCT` (default 60%) in `compress.py`
- Modify `_safe_split()` for different keep/compress strategies
- Customize prompts in `prompts/` directory

---

## 13. Known Technical Debt

1. **`llm_repl.py`** — 1600+ lines, mixes UI, orchestration, business logic
2. **Global state** — `_active_repls`, `tool_logger`, module-level singletons
3. **Circular imports** — `llm_repl` ↔ `chat_helpers` ↔ `compress` ↔ `llm_taskrouter`
4. **Inconsistent error handling** — Some functions return error strings, others raise
5. **No type stubs** — Many `Any` types, incomplete type hints
6. **Test coverage** — Limited to unit tests, no integration test suite

---

## 14. Migration Path (Suggested)

```
Phase 1: Extract REPL core → llm_repl_core.py (state machine only)
Phase 2: Introduce Config class → single source of truth
Phase 3: Plugin system for tools/skills/backends
Phase 4: Async-first tool protocol + streaming
Phase 5: Observability + multi-tenancy
```

---

*Generated from codebase analysis as of 2026-12-16. Update this document when making architectural changes.*
