
import os
import json
import yaml
from typing import Dict, Any, List, Optional, Callable, Tuple
from pathlib import Path
from pprint import pformat

try:
    from custom_logger import setup_logging
    logger = setup_logging("ToolRegistry")
except ImportError:
    import logging
    logger = logging.getLogger("ToolRegistry")


_TRUTHY = {"true", "1", "yes", "on", "y", "t"}
_FALSY = {"false", "0", "no", "off", "n", "f", "none", "null", ""}

class ToolArgumentCoercionError(ValueError):
    """Raised when a tool argument cannot be coerced to its declared type."""


def _coerce_to_type(value: Any, want: str, arg_name: str) -> Any:
    """Coerce *value* to the JSON-schema type *want*, or raise.

    Explicit by-design: bare bool() is forbidden because bool("1234")
    is True. Only canonical truthy/falsy spellings convert.
    """
    if want in ("any", "null") or value is None:
        return value

    types = {want} if isinstance(want, str) else set(want)

    if "string" in types and not isinstance(value, str):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        if isinstance(value, (list, dict)):
            return json.dumps(value)
        raise ToolArgumentCoercionError(
            f"argument '{arg_name}': cannot coerce {type(value).__name__} to string")

    if "integer" in types and not isinstance(value, bool):
        if isinstance(value, str):
            try:
                if value.endswith("'") or value.endswith('"'):
                    logger.warning(f"Coerce: Strange string formation - {value} - extra quotes")
                    value = value.strip("'").strip('"') # in case nested quotes - bugfix
                return int(value.strip())
            except ValueError:
                pass
            raise ToolArgumentCoercionError(
                f"argument '{arg_name}': cannot coerce {value!r} to integer")

    if "number" in types and not isinstance(value, bool):
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                pass
        raise ToolArgumentCoercionError(
            f"argument '{arg_name}': cannot coerce {value!r} to number")
    if "boolean" in types and not isinstance(value, bool):
        low = value.strip().lower()
        if low in _TRUTHY:
            return True
        if low in _FALSY:
            return False
        if isinstance(value, (list, dict)) and not value:
            return False  # "[]" / "{}" spelled as empty containers
        raise ToolArgumentCoercionError(
            f"argument '{arg_name}': cannot unambiguously coerce "
            f"{value!r} to boolean")

    if "array" in types and not isinstance(value, list):
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                return parsed
            return [value]  # single string meant as a one-element list
        if isinstance(value, (dict, set, tuple)):
            return list(value)
        return [value]

    if "object" in types and not isinstance(value, dict):
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                return parsed
        raise ToolArgumentCoercionError(
            f"argument '{arg_name}': expected an object, got {value!r}")

    return value


def coerce_arguments(tool: "Tool", kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Coerce *kwargs* against the tool's declared JSON-schema types."""
    props = tool.parameters.get("properties", {}) or {}
    errors = []
    out = dict(kwargs)
    for key, spec in props.items():
        if key not in out:
            continue
        want = spec.get("type")
        if not want:
            continue
        try:
            out[key] = _coerce_to_type(out[key], want, key)
        except ToolArgumentCoercionError as e:
            errors.append(str(e))
    if errors:
        raise ToolArgumentCoercionError("; ".join(errors))
    return out


class Tool:
    """A tool definition combining metadata and implementation."""
    """ Schema:
            tools = [
            {
                "type": "function",
                "name": "get_horoscope",
                "strict": True,
                "description": "Get today's horoscope for an astrological sign.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "sign": {
                            "type": "string",
                            "description": "An astrological sign like Taurus or Aquarius",
                        },
                    },
                    "required": ["sign"],
                    "additionalProperties": False,
                },
            },
        ]

    """

    def __init__(self, name: str, description: str, func: Callable, parameters: Dict[str, Any]):
        self.name = name
        self.description = description
        self.func = func
        self.parameters = parameters

        # Validate parameters
        if not isinstance(parameters, dict):
            raise ValueError(f"Parameters for tool '{name}' must be a dictionary.")
        parameters_json = json.dumps(parameters) # Validate JSON schema

    def to_openai_schema(self) -> Dict[str, Any]:
        """Convert tool metadata to OpenAI function calling schema."""
        parameters_json = json.dumps(self.parameters) # Validate JSON schema
        return {
            "type": "function",
            "function": {
                "name": str(self.name),
                "description": str(self.description),
                "parameters": self.parameters
            }
        }

class ToolPolicyError(Exception):
    pass


class ToolCallResult(dict):
    def __init__(self, *, tool_call_id, name, content, max_length=4000):
        super().__init__(
            role="tool",
            tool_call_id=tool_call_id,
            name=name,
            content=content,
        )
        self.max_length = max_length

    def to_message(self, max_length=None):
        limit = max_length or self.max_length
        content = self["content"]
        omitted = len(content) - limit

        try:
            content = json.dumps(content, indent=2)
        except TypeError:
            content = pformat(content)

        if len(content) > limit:
            content = (
                content[:limit//2]
                + f"...[{omitted} characters omitted]..."
                + content[-limit//2:]
            )

        return {
            "role": self["role"],
            "tool_call_id": self["tool_call_id"],
            "name": self["name"],
            "content": content,
        }

    def to_archive(self):
        return dict(self)

    @property
    def tool_call_id(self):
        return self["tool_call_id"]

    @property
    def name(self):
        return self["name"]

    @property
    def content(self):
        return self["content"]


class PathAccessError(Exception):
    pass


def resolve_allowed_path(path: str, roots: list[Path]) -> Path:
    candidate = Path(path).expanduser().resolve()

    for root in roots:
        root = root.resolve()
        try:
            candidate.relative_to(root)
            return candidate
        except ValueError:
            continue

    raise PathAccessError(f"Path outside permitted workspace: {path}\nAllowed root paths: {roots}")

def _check_aliases(kwargs, tool):
    aliases = getattr(tool, "__tool_aliases__", {})
    for key in list(kwargs):
        if key in aliases:
            target = aliases[key]
            if target in kwargs:
                raise ValueError(
                    f"Both alias '{key}' and canonical parameter '{target}' provided"
                )
            kwargs[target] = kwargs.pop(key)
    return kwargs

class ToolRegistry:
    """Registry for managing and dispatching agent tools."""
    def __init__(self):
        self._tools: Dict[str, Tool] = {}
        self._disabled_tools = set(t for t in os.getenv("DISABLED_TOOLS", "").split(",") if t)
        self._banned_tools = set(t for t in os.getenv("BANNED_TOOLS", "").split(",") if t)
        self._allowed_paths = [Path(p) for p in os.getenv("ALLOWED_PATHS", "").split(",") if p]
        self._allowed_paths.append(Path.cwd())
        self._tool_call_counts = {}

    def get_allowed_paths(self) -> str:
        return "\n".join(str(p) for p in self._allowed_paths)

    def allow_path(self, path: Path):
        self._allowed_paths.append(path)

    def register(self, name: str, description: str, func: Callable, parameters: Dict[str, Any]):
        """Register a new tool."""
        if name in self._tools:
            logger.warning(f"Tool '{name}' is already registered. Overwriting.")

        self._tools[name] = Tool(name, description, func, parameters)
        self._tool_call_counts[name] = 0
        logger.info(f"Tool '{name}' registered successfully.")

    def disable_tool(self, name: str):
        """Disable a tool by name."""
        if name == "*":
            self._disabled_tools = set(self._tools.keys())
            return
        self._disabled_tools.add(name)

    def enable_tool(self, name: str):
        """Enable a tool by name."""
        if name == "*":
            self._disabled_tools = set()
            return
        self._disabled_tools.discard(name)

    def enable_tool_if_not_banned(self, name: str) -> bool:
        """Enable a tool by name only if it's not banned.

        Returns:
            True if tool was enabled, False if tool is banned or doesn't exist.
        """
        if name in self._banned_tools:
            logger.warning(f"Tool '{name}' is banned and cannot be enabled.")
            return False
        if name not in self._tools:
            logger.warning(f"Tool '{name}' not found in registry.")
            return False
        self._disabled_tools.discard(name)
        return True

    def ban_tool(self, name: str):
        """Permanently ban a tool from being re-enabled."""
        self._banned_tools.add(name)
        self._disabled_tools.add(name)

    def unban_tool(self, name: str):
        """Remove a tool from the banned list."""
        self._banned_tools.discard(name)

    def is_banned(self, name: str) -> bool:
        """Check if a tool is banned."""
        return name in self._banned_tools

    def get_banned_tools(self) -> List[str]:
        """Get list of banned tools."""
        return list(self._banned_tools)


    def get_tool(self, name: str) -> Optional[Tool]:
        """Retrieve a tool by name."""
        return self._tools.get(name)

    def execute(self, tool_name: str, **kwargs) -> str:
        """Execute a tool by name with provided arguments."""
        logger.info("Tool execute: %s, kwargs=%r", tool_name, kwargs)
        tool = self.get_tool(tool_name)
        if not tool:
            return f"Error: Tool '{tool_name}' not found in registry."

        try:
            # Simple validation: check if all required parameters are present
            required = self._get_required_params(tool.parameters)
            missing = [p for p in required if p not in kwargs]
            if missing:
                return f"Error: Tool '{tool_name}' is missing required arguments: {missing}"

            kwargs = _check_aliases(kwargs, tool)

            # Coerce arguments to declared schema types before dispatch.
            try:
                kwargs = coerce_arguments(tool, kwargs)
            except ToolArgumentCoercionError as e:
                return (f"Error: Tool '{tool_name}' received arguments of "
                        f"the wrong type: {e}. Correct the values and retry.")

            # validate policy:
            kwargs = self._validate_policy(tool_name, tool, kwargs)
            result = tool.func(**kwargs)
            self._tool_call_counts[tool_name] += 1

            if result is None:
                logger.error("Tool '%s' returned None", tool_name)
                return f"Error: tool '{tool_name}' returned None instead of a result."

            if not isinstance(result, str):
                result = str(result)

            return result
        except Exception as e:
            logger.exception(f"Error executing tool '{tool_name}': {e}")
            return f"Error executing tool '{tool_name}': {str(e)}"

    def get_description(self, tool_name):
        tool = self._tools.get(tool_name)
        if tool:
            return tool.description

    def get_parameter_help(self, tool_name):
        tool = self._tools.get(tool_name)
        if tool:
            params = tool.parameters.get("properties")
        if not params:
            return "This tool takes no parameters"
        return "\n".join([f"{k}: {v.get('description')} ({v.get('type')}) " for k, v in params.items()])

    def get_tool_call_counts_sorted(self):
        return sorted(self._tool_call_counts.items(), key=lambda x: x[1], reverse=True)

    def _validate_policy(self, tool_name, tool, kwargs) -> dict:
        if tool_name in self._disabled_tools:
            raise ToolPolicyError(f"Error: Tool '{tool_name}' is disabled.")
        # Check allowed paths
        properties = tool.parameters.get("properties", {})
        for k, v in properties.items():
            if (k in ["path", "cwd"]
                or "path" in k):
                path = kwargs.get(k)
                if path:
                    path = resolve_allowed_path(path, self._allowed_paths)
                    kwargs[k] = str(path)
        # if tool_name.startswith("run_"):
        #     props = properties.get("command")
        #     if props:
        #         if isinstance(props, dict):
        #             logger.debug(props)
        #             return kwargs

        #         for c in props.split(" "):
        #             if c.lower() in ["rm", "mv", "ls", "cat", "cp", "move", "delete", "rmdir"]:
        #                 paths = props[props.index(c)]
        #                 for path in paths:
        #                     try:
        #                         p = Path(path).resolve()
        #                         if p:= resolve_allowed_path(str(p), self._allowed_paths):
        #                             return kwargs
        #                     except ValueError:
        #                         continue

        return kwargs

    def _get_required_params(self, parameters: Dict[str, Any]) -> List[str]:
        """Extract required parameters from JSON schema."""
        try:
            return parameters.get("required", [])
        except Exception:
            return []

    def list_tools(self) -> List[str]:
        """List all registered tool names."""
        return list(k for k in self._tools.keys() if k not in self._disabled_tools)

    def get_all_schemas(self) -> List[Dict[str, Any]]:
        """Get OpenAI schemas for all registered tools."""
        return [tool.to_openai_schema() for tool in self._tools.values() if tool.name not in self._disabled_tools]

    def get_map(self) -> Dict[str, Callable]:
        """Return a mapping of name to function for legacy support."""
        return {name: tool.func for name, tool in self._tools.items() if name not in self._disabled_tools}

registry = ToolRegistry()
logger.info(f"Tool registry initialized. Allowed paths: {registry._allowed_paths}")
