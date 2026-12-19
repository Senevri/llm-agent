# Tool Migration Tracker

## Completed

### Files with proper docstrings/migrated:
- [x] `jinja_tool_creator.py` - Core infrastructure complete
- [x] `agent_tools.py` - `tool_now()`, `read_file()` migrated
- [x] `local_llm_repl.py` - `execute_code()` migrated

## In Progress

### Files needing attention:
- [ ] `agent_tools.py` - Still needs work on remaining functions
- [ ] `context_tools.py` - Check for migration opportunities
- [ ] `bash_tools.py` - Already has some structure
- [ ] `edit_tools.py` - Already migrated mostly
- [ ] `web_search.py` - Check current state

## Migration Pattern

For each function to migrate:

### Step 1: Ensure Docstring
```python
def my_function(param: str) -> str:
    """Brief description of what the function does.

    Args:
        param: Description of what the parameter does

    Returns:
        Description of what is returned

    Example:
        >>> my_function("value")
        "result"
    """
```

### Step 2: Use with_jinja_tool_if_needed
```python
from .jinja_tool_creator import with_jinja_tool_if_needed

with_jinja_tool_if_needed(
    my_function,
    # Description is auto-generated from docstring
    # Required params auto-detected
)
```

### Step 3: Update TOOL_MAP
```python
TOOL_MAP = {
    "tooldict_map": {
        ...existing tools...
        # Migrated tools will be here via decorator
    },
    "start_text_tokens": [
        ...existing tools...
    ],
    # ...rest of config
}
```

## Testing

After migration, test with:
```python
from agent.tools.agent_tools import TOOLDICT
import json

# Verify schema is valid JSON
for name, tool in TOOLDICT.items():
    print(f"Validating {name}...")
    # Check schema is properly formatted