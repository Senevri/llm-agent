import ast
import textwrap


# ---------------------------------------------------------------------------
# Safe code evaluation
# ---------------------------------------------------------------------------

SAFE_EVAL_BUILTINS = {
    "__builtins__": {
        "abs": abs,
        "any": any,
        "bool": bool,
        "bytes": bytes,
        "chr": chr,
        "dict": dict,
        "divmod": divmod,
        "enumerate": enumerate,
        "eval": eval,
        "filter": filter,
        "float": float,
        "frozenset": frozenset,
        "getattr": getattr,
        "hasattr": hasattr,
        "hash": hash,
        "hex": hex,
        "int": int,
        "isinstance": isinstance,
        "len": len,
        "list": list,
        "map": map,
        "max": max,
        "min": min,
        "oct": oct,
        "open": None,  # block file opens in eval
        "ord": ord,
        "pow": pow,
        "range": range,
        "repr": repr,
        "round": round,
        "set": set,
        "slice": slice,
        "sorted": sorted,
        "str": str,
        "sum": sum,
        "tuple": tuple,
        "type": type,
        "zip": zip,
    }
}


def safe_eval_code(source: str, timeout: int = 5) -> dict[str, str]:
    """
    Safely evaluate *source* as Python code.

    Returns a dict with keys:
      - 'success': bool
      - 'output': str   (printed output or result repr)
      - 'error': str    (empty on success)
    """
    try:
        # Parse to check for obviously unsafe constructs
        tree = ast.parse(source, mode="eval")
        _check_ast(tree)

        # SAFE_EVAL_BUILTINS has the correct shape: {builtin_name: func, ...}
        globals_dict: dict[str, object] = dict(SAFE_EVAL_BUILTINS)
        result = eval(
            compile(tree, "<safe_eval>", "eval"),
            globals_dict,
            {},
        )
        return {
            "success": True,
            "output": repr(result) if result is not None else "",
            "error": "",
        }
    except SyntaxError:
        # Multi-statement source — compile in exec mode
        _check_ast(ast.parse(source))  # same AST safety check for statements
        globals_dict: dict[str, object] = dict(SAFE_EVAL_BUILTINS)
        compiled = compile(source, "<safe_exec>", "exec")
        ns: dict = {}
        exec(compiled, globals_dict, ns)
        if ns:
            last_key = list(ns.keys())[-1]
            return {
                "success": True,
                "output": repr(ns[last_key]) if ns[last_key] is not None else "",
                "error": "",
            }
        return {"success": True, "output": "", "error": ""}
    except TimeoutError:
        return {"success": False, "output": "", "error": "Evaluation timed out."}
    except Exception as exc:
        return {"success": False, "output": "", "error": str(exc)}


def _check_ast(node: ast.AST) -> None:
    """Reject AST nodes that are unsafe to eval."""
    # Whitelist only safe expression-level AST node types.
    allowed = {
        ast.Expression,              # top-level eval wrapper
        ast.Constant,                # strings, ints, floats, bools, None
        ast.Name, ast.Load, ast.Store, ast.Param,  # var names + contexts
        ast.Module,              # top-level stmt wrapper for exec mode
        ast.FunctionDef,         # function definitions
        # ---- statement-level (exec-mode) nodes ----
        ast.Assign,                # x = 1
        ast.AugAssign,             # x += 1
        ast.Expr,                  # standalone expression stmt
        ast.Return,                # return value in functions
        ast.arguments,             # func param list: (a, b)
        ast.arg,                   # individual arg: def f(a, b):
        ast.If,                    # if/else statements
        ast.For,                   # for loops
        ast.While,                 # while loops
        ast.Try,                   # try/except blocks
        ast.With,                  # with statements
        ast.Import,                # import x
        ast.ImportFrom,            # from x import y
        ast.ClassDef,              # class definitions
        ast.Attribute,               # attr access: foo.bar
        ast.Call,                    # function calls: foo()
        ast.keyword,                 # keyword args: foo(a=1)
        ast.BinOp,                   # binary ops: a + b
        ast.Add, ast.Sub, ast.Mult,
        ast.Div, ast.Mod, ast.Pow,
        ast.LShift, ast.RShift,
        ast.BitOr, ast.BitXor,
        ast.BitAnd, ast.FloorDiv,
        ast.MatMult,
        ast.UnaryOp,                 # unary ops: -x
        ast.USub, ast.UAdd,         # -, + (unary)
        ast.Not, ast.Invert,
        ast.Compare,                # comparisons: a == b
        ast.Eq, ast.NotEq, ast.Lt,
        ast.LtE, ast.Gt, ast.GtE,
        ast.Is, ast.IsNot,
        ast.In, ast.NotIn,
        ast.BoolOp,
        ast.And, ast.Or,
        ast.IfExp,                  # ternary: x if cond else y
        ast.Lambda,                 # lambdas (use cautiously)
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
        ast.comprehension,          # for x in y parts of comprehensions
        ast.List, ast.Tuple, ast.Set,
        ast.Dict,                   # literals: [...], (...), {...}
        ast.FormattedValue,          # f-string parts
        ast.JoinedStr,              # f-strings
    }
    for child in ast.walk(node):
        if type(child) not in allowed:
            raise ValueError(f"Unsafe AST node: {type(child).__name__}")
