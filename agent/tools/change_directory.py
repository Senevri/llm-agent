# change_directory.py
"""Change the agent's working directory (process CWD).

The registry guard (ToolRegistry._validate_policy) resolves any parameter
named *path or *cwd against ALLOWED_PATHS before the function runs, so the
`path` argument arrives already absolute and vetted. A local re-check is
kept for call paths that bypass the registry (direct TOOL_MAP dispatch).
"""
import os
import sys
import logging
from pathlib import Path

try:
    import tools  # noqa: F401
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import WORKSPACE_DIR

try:
    from skill_system.tool_registry import resolve_allowed_path, PathAccessError
except ImportError:
    class PathAccessError(Exception):
        pass

    def resolve_allowed_path(path, roots):
        return Path(path).expanduser().resolve()

from custom_logger import setup_logging

logger = setup_logging()
exc_logger = setup_logging("ExceptionLogger", level="ERROR")



# Tracked at import so action='reset' can always find its way home.
_ORIGINAL_CWD = Path.cwd().resolve()


def get_cwd() -> str:
    """Return the current working directory."""
    return str(Path.cwd())


def change_directory(path: str = "", action: str = "cd",
                     allow_new_root: bool = False) -> str:
    """Change the CWD used by run_bash and relative-path tools.

    action:
      - "cd"        : change into `path` (must be a directory)
      - "cd_parent" : change into the directory containing `path`
      - "reset"     : return to the directory the agent started in
    allow_new_root: add the target to the registry's
        allowed paths so file access follows the cd.
    """

    if action == "reset":
        target = _ORIGINAL_CWD
    else:
        if not path:
            return f"Error: 'path' is required for action '{action}'."
        candidate = Path(path)
        if action == "cd_parent":
            candidate = candidate.parent
        try:
            roots = _allowed_roots()
            candidate = resolve_allowed_path(str(candidate), roots)
        except PathAccessError as e:
            return f"Error: {e}"
        target = candidate
    if not target.exists():
        return f"Error: path does not exist: {target}"
    if not target.is_dir():
        return f"Error: not a directory: {target}"
    prev = get_cwd()
    try:
        os.chdir(target)
    except OSError as e:
        return f"Error: chdir failed: {e}"
    if allow_new_root:
        _grant_access(target)
    logger.info("Changed directory: %s -> %s", prev, target)
    return f"Changed working directory: {prev} -> {get_cwd()}"


def _allowed_roots():
    """Roots for the fallback guard when the registry didn't vet `path`."""
    try:
        from skill_system.tool_registry import registry
        roots = list(getattr(registry, "_allowed_paths", []))
    except Exception as ex:
        exc_logger.info(ex, stack_info=True)

        roots = []
    return roots or [WORKSPACE_DIR, _ORIGINAL_CWD]


def _grant_access(target: Path):
    try:
        from skill_system.tool_registry import registry
        registry.allow_path(target)
        logger.info("Granted access to new root: %s", target)
    except Exception as e:
        logger.warning("Could not update allowed paths: %s", e)

CHANGE_DIR_TOOLS = [{
    "type": "function",
    "function": {
        "name": "change_dir",
        "description": (
            "Change the agent's working directory. Subsequent run_bash "
            "calls and relative file paths resolve against the new CWD. "
            "path must be inside an allowed directory."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Target directory, or a file inside it "
                                   "when action='cd_parent'."
                },
                "action": {
                    "type": "string",
                    "enum": ["cd", "cd_parent", "reset"],
                    "description": "cd: enter path. cd_parent: enter its "
                                   "parent. reset: startup directory. "
                                   "Default: cd."
                },
                "allow_new_root": {
                    "type": "boolean",
                    "description": "Also add the target to the allowed "
                                   "paths so access follows the cd."
                }
            },
            "required": []
        }
    }
}]

TOOL_DEFS = {d["function"]["name"]: d for d in CHANGE_DIR_TOOLS}
