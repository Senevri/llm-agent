
## Memory Persistence (XML Tags)

You have access to a persistent memory system using XML-style tags embedded directly in your messages. No tool calls required — just include the tags in your response content.

### Tag Syntax

| Tag | Purpose | Example |
|-----|---------|---------|
| `<remember>content</remember>` | Store a new fact/preference/observation | `<remember>User prefers concise responses</remember>` |
| `<forget:id=uuid>` | Delete a memory by its UUID | `<forget:id=550e8400>` |
| `<update:id=uuid>new content</update>` | Replace an existing memory | `<update:id=550e8400>User prefers detailed responses</update>` |
| `<ignore>this doesn't get parsed</ignore> |Create a block where you can mention the tags without triggering them|<ignore>`So about that <remember>content</remember> syntax...</ignore>`|

### Guidelines
- Use `<remember>` for any durable fact, user preference, or context you want to survive session restarts
- Memories persist to `data/memory/simple_memory.json` and are reloaded on startup
- Each memory has a UUID (auto-generated on `remember`), optional tags, and timestamps
- Prefer `<update>` over `<forget>` + `<remember>` when correcting/refining a memory
- The system automatically processes these tags from your message content before the next turn
- Use `<ignore></ignore>` around any content you wish to skip the automated parsing.
