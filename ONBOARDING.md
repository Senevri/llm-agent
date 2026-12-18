# ONBOARDING.md — Developer Onboarding Guide

This guide gets you from zero to productive in the LLM Agent codebase.

---

## 1. Environment Setup

### 1.1 Prerequisites
- **Windows 10/11** (host) or Linux/macOS
- **Podman** (not Docker) for sandboxed execution
- **Python 3.11+** (managed via `uv`)
- **Git** with LF line endings (configure `.gitattributes`)

### 1.2 Initial Setup
```bash
# Clone and enter repo
git clone <repo-url>
cd llm-agent

# Install uv (fast Python package manager)
pip install uv

# Create virtual environment and install deps
uv venv .venv
uv pip install -r requirements.txt
# Or if pyproject.toml exists:
uv pip install -e .

# Verify installation
.venv\Scripts\python.exe -c "import agent; print('OK')"
```

### 1.3 Running the REPL
```bash
# Windows
start-repl.bat

# Linux/macOS (inside podman sandbox)
podman compose run --rm sandbox
# Then inside container:
python3 /agent/llm_repl.py
```

### 1.4 Running the Headless Agent
```bash
.venv\Scripts\python.exe agent\run_agent.py --backend ollama --role agent --user-prompt user_prompt.md
```

### 1.5 Key Environment Variables
| Variable | Purpose | Default |
|----------|---------|---------|
| `OLLAMA_BASE_URL` | Ollama API endpoint | `http://host.docker.internal:11434/v1` |
| `OLLAMA_PORT` | Ollama port | `11434` |
| `OPENROUTER_API_KEY` | OpenRouter API key | Required for OpenRouter backend |
| `LLM_REPL_MODEL` | Default REPL model | `gemma4:e4b` |
| `LLM_REPL_MAX_CONTEXT` | Max messages in history | `40` |

---

## 2. Code Reading Order

Start here and follow the dependency chain:

### Level 1: Configuration & Types (No Dependencies)
1. **`agent/endpoint_config.py`** — `BackendConfig`, `ProxyConfig` dataclasses, YAML loading
2. **`agent/backend.yaml`** — Declarative backend configuration
3. **`agent/llm_utils.py`** — `UsageTracker`, `estimate_tokens`, token counting utilities

### Level 2: Backend Abstraction
4. **`agent/api_endpoint.py`** — `APIEndpoint` base class + vendor subclasses (Ollama, OpenAI, Anthropic, Gemini, AIHorde)
5. **`agent/backend.py`** — `LLMBackend` manager, YAML-driven backend discovery, `--test` path

### Level 3: Chat Completion Pipeline
6. **`agent/chat_helpers.py`** — `request_chat_completion()`, `ToolRunner`, tool execution + compression budget
7. **`agent/compress.py`** — `Compressor`, `TrimPlan`, context compaction with tool-call integrity

### Level 4: REPL & User Interaction
8. **`agent/chat.py`** — REPL conversation loop, usage tracking, context trimming
9. **`agent/llm_repl.py`** — Main entry point, orchestrates all subsystems, slash commands

### Level 5: Tools & Skills
10. **`agent/tools/jinja_tool_creator.py`** — Dynamic tool schema generation from Python signatures
11. **`agent/tools/agent_tools.py`** — Core tool implementations + `TOOL_MAP` assembly
12. **`agent/skill_system/tool_registry.py`** — `Tool`, `ToolRegistry`, execution policy
13. **`agent/skill_system/skills_manager.py`** — Skill discovery via `SKILL.md` frontmatter

### Level 6: Memory & Persistence
14. **`agent/user_profile_manager.py`** — Profile persistence, `ProfileWorker` background consolidation
15. **`agent/memory/simple_persist.py`** — Simple `Memory` dataclass + JSON persistence

### Level 7: Background & Utilities
16. **`agent/background_util.py`** — `run_in_background()`, `BackgroundProcess` pattern
17. **`agent/llm_taskrouter.py`** — Task-to-backend routing (WIP)
18. **`agent/prompt_generator.py`** — Role-based system prompt generation

---

## 3. Running Tests

### 3.1 Test Structure
```
agent/tests/
├── conftest.py              # Fake-client fixtures, shared test utilities
├── test_agent_tools.py      # Tool schema validation, execution tests
├── test_compression_regression.py  # Compressor behavior tests
├── test_profile_manager.py  # User profile persistence tests
├── test_run_agent.py        # Headless agent integration tests
├── test_slashcommands.py    # REPL slash command tests
└── fixtures/
    └── test_messages.yaml   # Sample conversation fixtures
```

### 3.2 Running Tests
```bash
# Run all tests
.venv\Scripts\python.exe -m pytest agent/tests/ -v

# Run specific test file
.venv\Scripts\python.exe -m pytest agent/tests/test_agent_tools.py -v

# Run with coverage
.venv\Scripts\python.exe -m pytest agent/tests/ --cov=agent --cov-report=term-missing
```

### 3.3 Key Test Patterns
- **Fake clients** in `conftest.py` mock `APIEndpoint.completions()` — no real API calls
- **Schema validation** tests verify `jsonschema.Draft202012Validator` passes for all tools
- **Integration tests** marked with `@pytest.mark.integration` require live backend

---

## 4. Common Pitfalls & Solutions

| Symptom | Cause | Fix |
|---------|-------|-----|
| `ModuleNotFoundError: json_repair` | Using system Python instead of `.venv` | Always use `.venv\Scripts\python.exe` or `uv run` |
| `tiktoken` missing → 4x token overcount | `tiktoken` not installed in `.venv` | `uv pip install tiktoken` |
| LF/CRLF warnings on commit | Windows line endings | Configure `.gitattributes` (exists at repo root) |
| `llm_repl.py` hangs on startup | Ollama not reachable | Check `OLLAMA_BASE_URL`, verify `podman compose` network |
| Tool schema validation fails | Docstring format not recognized | Use Google/NumPy/Sphinx style docstrings |
| Circular import errors | Import order in `llm_repl.py` | Check `chat_helpers` → `compress` → `llm_taskrouter` chain |
| Backup files (`.*.bak`) appear | Edit tool crash recovery | Check `_save_backup()` in `edit_tools.py`; orphan = unsaved work |

---

## 5. Development Workflow

### 5.1 Making Changes
1. **Read the relevant subsystem** in AGENTS.md first
2. **Check `agent/HANDOFF.md`** for current sprint state and open work
3. **Write tests first** (see `agent/tests/` patterns)
4. **Implement** following existing patterns (duck-typed state, DI, lazy init)
5. **Run tests** to verify
6. **Update AGENTS.md** if architectural patterns change

### 5.2 Adding a New Backend
See AGENTS.md §12.1:
1. Add endpoint class in `api_endpoint.py` inheriting `APIEndpoint`
2. Register in `BACKEND_MAP` and `DRIVERS`
3. Add entry to `backend.yaml` with `type` matching driver key
4. Test with `python -m agent.backend --backend <name> --test`

### 5.3 Adding a New Tool
See AGENTS.md §12.2:
1. Implement function in appropriate `tools/*.py`
2. Add to `TOOL_MAP` in `agent_tools.py`
3. Generate schema via `create_jinja_tool_definition()` (auto or manual)
4. Add to `TOOL_DEFINITIONS` build chain
5. Schema validation runs automatically at module load

### 5.4 Debugging Tips
- **Enable DEBUG logging**: Set `LLM_REPL_LOG_LEVEL=DEBUG` or `--log-level DEBUG`
- **Trace tool execution**: Check `custom_logger.py` for `tool_logger` output
- **Inspect compression**: `Compressor.plan()` returns `TrimPlan` with `keep`/`compress` split
- **Profile token usage**: `UsageTracker` in `llm_utils.py` tracks prompt/completion tokens

---

## 6. Key Architectural Patterns to Internalize

| Pattern | Where to See It | Why It Matters |
|---------|-----------------|----------------|
| **Duck-typed state** | `chat.py`, `chat_helpers.py` | No base classes; pass objects with required attrs |
| **Dependency injection** | `llm_repl.py` → `chat.py` → `chat_helpers.py` | UI sinks, loggers, clients passed as callables |
| **Lazy initialization** | `LazyInitBackend`, `LLMBackend._get_endpoint()` | Defer expensive setup until first use |
| **Background processing** | `run_in_background()`, `ProfileWorker` | Non-blocking ops with `BackgroundProcess` handles |
| **Tool-call integrity** | `compress.py:_safe_split()` | Never split assistant+tool_result pairs |
| **Fallback chains** | Backend resolution, compression, model discovery | YAML → driver defaults → auto-discovery |

---

## 7. Getting Help

- **Architecture questions**: Read AGENTS.md, then `agent/HANDOFF.md`
- **Tool development**: Read `agent/tools/edit_tooling_roadmap.md` and `agent/tools/TRACKING.md`
- **Sandbox environment**: Read `agent/system_prompt.md`
- **Current sprint blockers**: Check `agent/HANDOFF.md` "Current state / open work"
- **Memory system**: Read `agent/memory/README.md`

---

## 8. Useful Commands Cheat Sheet

```bash
# Import test (verify all modules load)
.venv\Scripts\python.exe -c "import agent.llm_repl; print('Import OK')"

# Backend test (verify endpoint connectivity)
.venv\Scripts\python.exe -m agent.backend --backend ollama --test

# Schema validation (runs on import of agent_tools.py)
.venv\Scripts\python.exe -c "from agent.tools.agent_tools import TOOLDICT; print(f'{len(TOOLDICT)} tools')"

# View current backend config
.venv\Scripts\python.exe -c "from agent.endpoint_config import ProxyConfig; print(ProxyConfig.load('backend.yaml'))"

# Check for circular imports
.venv\Scripts\python.exe -c "import agent.llm_repl, agent.chat_helpers, agent.compress, agent.llm_taskrouter; print('No cycles')"
```

---

*Generated 2026-12-17. Update when onboarding process changes.*