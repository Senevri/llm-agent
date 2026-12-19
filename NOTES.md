# HANDOFF — memory-tag pipeline + logging debugging (Dec 18, end of day)

## Repo state
- Memory tag pipeline implemented in `chat.py:_process_memories()` and `memory/simple_persist.py`
- Tags: `<remember>`, `<forget:id=...>`, `<update:id=...>` parsed by `TagUtility`
- `SimpleMemory` dataclass has `tags: list[str]` field but nothing reads/writes it yet
- Logger/compressor debugging in progress (Bug A was false alarm)

## Dec 19 Updates (pre-bed review)
- ✅ Added memory tag syntax to system prompt (`data/prompts/snippets/agent.md`)
- ✅ Documented memory subsystem in AGENTS.md (Section 8)
- ✅ Updated memory.md with durable facts
- ✅ Updated todo.md and plan.md with integration tasks
- ⏳ Still need: wire SimpleMemory into agent init, implement context injection, resolve trim gate inconsistency

## Open items for next session
1. **Memory integration**: Initialize SimpleMemory in chat.py/run_agent.py, hook into message pipeline
2. **Context injection**: Fetch relevant memories by tag/semantic match before LLM call
3. **Trim gate**: Choose single estimation strategy (chat.py pre-send OR run_agent.py pre-call)
4. **Tag utilization**: Populate and query `SimpleMemory.tags` field
5. **Persistence verification**: Ensure `data/memory/` directory exists, test JSON survival across restarts
