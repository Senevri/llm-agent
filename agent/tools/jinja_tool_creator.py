#!/usr/bin/env python3
"""
jinja_tool_creator.py — Utility for creating Jinja tool definitions from Python functions.

This module provides both a CLI and a programmatic API for generating Jinja-compatible
tool definitions (JSON schema) from Python functions with automatic parameter extraction.

Usage as CLI:
    python -m agent.tools.jinja_tool_creator --file my_module.py --function my_func --name my_tool --description "Does something"

Usage as module:
    from agent.tools.jinja_tool_creator import create_jinja_tool
    jinja_def, func = create_jinja_tool("my_module.py", "my_func", name="my_tool", description="Does something")
"""

from __future__ import annotations

import argparse
import collections.abc
import importlib.util
import inspect
import json
import sys
import types
import typing
from pathlib import Path
from typing import Any, Callable, Optional


def extract_function_signature(func: Callable) -> dict[str, Any]:
    """
    Extract parameter information from a function signature.

    Returns a dict with:
    - parameters: dict of parameter name -> {type, description, default, required}
    - return_annotation: return type annotation
    - docstring: function docstring
    """
    sig = inspect.signature(func)
    docstring = inspect.getdoc(func) or ""

    # Get type hints with eval to resolve forward references
    try:
        type_hints = inspect.get_annotations(func, eval_str=True)
    except (NameError, AttributeError):
        # Fallback: use raw annotations from signature
        type_hints = {}
        for name, param in sig.parameters.items():
            if param.annotation != inspect.Parameter.empty:
                type_hints[name] = param.annotation
        if sig.return_annotation != inspect.Signature.empty:
            type_hints["return"] = sig.return_annotation

    parameters = {}
    for name, param in sig.parameters.items():
        # Skip self/cls for methods
        if name in ("self", "cls"):
            continue

        param_info = {
            "name": name,
            "kind": param.kind.name,
        }

        # Get type annotation
        if name in type_hints:
            param_info["annotation"] = type_hints[name]
        elif param.annotation != inspect.Parameter.empty:
            param_info["annotation"] = param.annotation
        else:
            param_info["annotation"] = Any

        # Get default value
        if param.default != inspect.Parameter.empty:
            param_info["default"] = param.default
            param_info["required"] = False
        else:
            param_info["required"] = True

        # Try to extract description from docstring
        param_info["description"] = _extract_param_description(docstring, name)

        parameters[name] = param_info

    return_annotation = type_hints.get("return", sig.return_annotation)
    if return_annotation == inspect.Signature.empty:
        return_annotation = Any

    return {
        "parameters": parameters,
        "return_annotation": return_annotation,
        "docstring": docstring,
    }


def _extract_param_description(docstring: str, param_name: str) -> str:
    """Extract parameter description from docstring (supports Google, NumPy, Sphinx styles)."""
    if not docstring:
        return ""

    lines = docstring.split("\n")
    in_args = False
    in_params = False

    for i, line in enumerate(lines):
        stripped = line.strip()

        # Check for Args/Parameters section headers
        if stripped.lower() in ("args:", "arguments:", "parameters:", "params:"):
            in_args = True
            in_params = True
            continue
        elif stripped.lower().endswith(":") and in_args and not in_params:
            # New section started
            break
        elif in_args and stripped and not stripped[0].isspace():
            # New top-level section
            break

        if in_params and stripped:
            # Check if this line documents our parameter
            # Formats: "param_name: description", "param_name (type): description", "*param_name: description"
            for prefix in (f"{param_name}:", f"{param_name} (", f"*{param_name}:"):
                if stripped.startswith(prefix):
                    # Get description (rest of line after colon)
                    desc = stripped[len(prefix) :].strip()
                    if desc.startswith(":"):
                        desc = desc[1:].strip()
                    # Check next lines for continuation
                    j = i + 1
                    while j < len(lines) and lines[j].startswith(" "):
                        desc += " " + lines[j].strip()
                        j += 1
                    return desc

    return ""


def _is_none_type(py_type: Any) -> bool:
    return py_type is types.NoneType or py_type is type(None)


def python_type_to_json_schema(py_type: Any) -> dict[str, Any]:
    """Convert a Python type annotation to a JSON Schema type."""
    origin = typing.get_origin(py_type)
    args = typing.get_args(py_type)

    if origin is not None:
        if _is_none_type(origin):
            return {"type": "null"}

        # Handle PEP 604 (X | Y) and typing.Union / Optional
        if origin in (typing.Union, types.UnionType):
            non_none = [a for a in args if not _is_none_type(a)]
            has_none = any(_is_none_type(a) for a in args)

            if len(non_none) == 1 and has_none:
                schema = python_type_to_json_schema(non_none[0])
                schema["nullable"] = True
                return schema

            return {"anyOf": [python_type_to_json_schema(a) for a in args]}

        # Handle list, List, typing.List
        if origin is list:
            item_schema = python_type_to_json_schema(args[0]) if args else {}
            return {"type": "array", "items": item_schema}

        # Handle dict, Dict, typing.Dict
        if origin is dict:
            return {"type": "object"}

        # Handle tuple, Tuple, typing.Tuple
        if origin is tuple:
            if len(args) == 2 and args[1] is Ellipsis:
                item_schema = python_type_to_json_schema(args[0])
                return {"type": "array", "items": item_schema}
            return {"type": "array"}

        # Handle set, Set, typing.Set, frozenset
        if origin in (set, frozenset):
            item_schema = python_type_to_json_schema(args[0]) if args else {}
            return {"type": "array", "items": item_schema, "uniqueItems": True}

        # Handle Literal
        if origin is typing.Literal:
            return {"enum": list(args)}

        # Handle Callable
        if origin in (typing.Callable, collections.abc.Callable):
            return {"type": "function"}

        # Handle other typing generics (Sequence, Mapping, Iterable, Collection, etc.)
        origin_name = getattr(origin, "__name__", "")
        if origin_name in ("Sequence", "Iterable", "Collection"):
            item_schema = python_type_to_json_schema(args[0]) if args else {}
            return {"type": "array", "items": item_schema}
        if origin_name == "Mapping":
            return {"type": "object"}

    # Handle basic types
    type_map: dict[Any, dict[str, Any]] = {
        str: {"type": "string"},
        int: {"type": "integer"},
        float: {"type": "number"},
        bool: {"type": "boolean"},
        types.NoneType: {"type": "null"},
        type(None): {"type": "null"},
        list: {"type": "array"},
        dict: {"type": "object"},
        set: {"type": "array", "uniqueItems": True},
        tuple: {"type": "array"},
        bytes: {"type": "string", "format": "byte"},
        bytearray: {"type": "string", "format": "byte"},
    }

    if py_type in type_map:
        return type_map[py_type]

    # Handle typing module types (non-generic)
    type_name = getattr(py_type, "__name__", str(py_type))
    typing_map = {
        "Any": {},
        "Str": {"type": "string"},
        "Int": {"type": "integer"},
        "Float": {"type": "number"},
        "Bool": {"type": "boolean"},
        "List": {"type": "array"},
        "Dict": {"type": "object"},
        "Set": {"type": "array", "uniqueItems": True},
        "Tuple": {"type": "array"},
        "Optional": {},  # Handled above
        "Union": {},  # Handled above
        "Literal": {},  # Handled above
        "Callable": {"type": "function"},
        "Sequence": {"type": "array"},
        "Mapping": {"type": "object"},
        "Iterable": {"type": "array"},
        "Collection": {"type": "array"},
    }

    if type_name in typing_map:
        return typing_map[type_name]

    # Handle Path and other path-like objects
    if type_name in ("Path", "PosixPath", "WindowsPath"):
        return {"type": "string", "format": "path"}

    # Default to object for custom types
    return {"type": "object"}


def create_jinja_tool_definition(
    func: Callable,
    name: Optional[str] = None,
    description: Optional[str] = None,
    required_params: Optional[list[str]] = None,
) -> dict[str, Any]:
    """
    Create a Jinja-compatible tool definition (OpenAI function calling format) from a Python function.

    Args:
        func: The Python function to create a tool for
        name: Tool name (defaults to function name)
        description: Tool description (defaults to function docstring)
        required_params: List of parameter names that are required (overrides auto-detection)

    Returns:
        A dict in the OpenAI function calling format:
        {
            "type": "function",
            "function": {
                "name": "...",
                "description": "...",
                "parameters": {
                    "type": "object",
                    "properties": {...},
                    "required": [...]
                }
            }
        }
    """
    sig_info = extract_function_signature(func)

    tool_name = name or func.__name__
    tool_description = description or sig_info["docstring"] or f"Calls {func.__name__}"

    properties = {}
    required = []

    for param_name, param_info in sig_info["parameters"].items():
        # Determine if required
        is_required = required_params and param_name in required_params
        if not is_required:
            is_required = param_info.get("required", True)

        # Build property schema
        prop_schema = python_type_to_json_schema(param_info["annotation"])

        # Add description if available
        if param_info.get("description"):
            prop_schema["description"] = param_info["description"]

        # Add default if available (for documentation)
        if "default" in param_info and param_info["default"] is not None:
            prop_schema["default"] = param_info["default"]

        properties[param_name] = prop_schema

        if is_required:
            required.append(param_name)

    return {
        "type": "function",
        "function": {
            "name": tool_name,
            "description": tool_description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


def load_function_from_file(file_path: str, function_name: str) -> Callable:
    """
    Load a function from a Python file.

    Args:
        file_path: Path to the Python file
        function_name: Name of the function to load

    Returns:
        The function object
    """
    path = Path(file_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    # Load the module
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load module from {file_path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)

    if not hasattr(module, function_name):
        raise AttributeError(f"Function '{function_name}' not found in {file_path}")

    func = getattr(module, function_name)
    if not callable(func):
        raise TypeError(f"'{function_name}' is not a callable function")

    return func


def create_jinja_tool(
    file_path: str,
    function_name: str,
    name: Optional[str] = None,
    description: Optional[str] = None,
    required_params: Optional[list[str]] = None,
) -> tuple[dict[str, Any], Callable]:
    """
    Create a Jinja tool definition from a Python file and function.

    This is the main programmatic API.

    Args:
        file_path: Path to the Python file containing the function
        function_name: Name of the function to wrap
        name: Tool name (defaults to function name)
        description: Tool description (defaults to function docstring)
        required_params: List of parameter names that are required

    Returns:
        Tuple of (jinja_tool_definition, function_object)
    """
    func = load_function_from_file(file_path, function_name)
    jinja_def = create_jinja_tool_definition(func, name, description, required_params)
    return jinja_def, func


def main():
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Create Jinja tool definitions from Python functions",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Basic usage - outputs JSON to stdout
  python -m agent.tools.jinja_tool_creator --file my_tools.py --function my_func

  # With custom name and description
  python -m agent.tools.jinja_tool_creator -f my_tools.py -fn my_func -n my_tool -d "Does something useful"

  # Specify required parameters explicitly
  python -m agent.tools.jinja_tool_creator -f my_tools.py -fn my_func --required param1 param2

  # Output to file
  python -m agent.tools.jinja_tool_creator -f my_tools.py -fn my_func -o tool_def.json

  # Pretty print
  python -m agent.tools.jinja_tool_creator -f my_tools.py -fn my_func --pretty
        """,
    )

    parser.add_argument(
        "-f", "--file",
        required=True,
        help="Path to the Python file containing the function",
    )
    parser.add_argument(
        "-fn", "--function",
        required=True,
        help="Name of the function to create a tool for",
    )
    parser.add_argument(
        "-n", "--name",
        help="Tool name (defaults to function name)",
    )
    parser.add_argument(
        "-d", "--description",
        help="Tool description (defaults to function docstring)",
    )
    parser.add_argument(
        "-r", "--required",
        nargs="*",
        default=[],
        help="List of required parameter names (overrides auto-detection)",
    )
    parser.add_argument(
        "-o", "--output",
        help="Output file path (defaults to stdout)",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty print JSON output",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Compact JSON output (no whitespace)",
    )

    args = parser.parse_args()

    try:
        jinja_def, func = create_jinja_tool(
            file_path=args.file,
            function_name=args.function,
            name=args.name,
            description=args.description,
            required_params=args.required if args.required else None,
        )

        # Format output
        if args.compact:
            json_str = json.dumps(jinja_def, separators=(",", ":"))
        elif args.pretty:
            json_str = json.dumps(jinja_def, indent=2)
        else:
            json_str = json.dumps(jinja_def)

        # Output
        if args.output:
            with open(args.output, "w") as f:
                f.write(json_str)
            print(f"Tool definition written to {args.output}", file=sys.stderr)
        else:
            print(json_str)

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
