"""Parse the supported QGIS raster expression subset and evaluate NumPy arrays."""

from __future__ import annotations

import ast
import math
import re
from typing import Any, Mapping, Sequence

_SAFE_CALLS = {
    "ln": "log",
    "log": "log",
    "log10": "log10",
    "log2": "log2",
    "exp": "exp",
    "sqrt": "sqrt",
    "abs": "abs",
    "sin": "sin",
    "cos": "cos",
    "tan": "tan",
    "asin": "arcsin",
    "acos": "arccos",
    "atan": "arctan",
    "floor": "floor",
    "ceil": "ceil",
    "round": "round",
    "min": "minimum",
    "max": "maximum",
    "minimum": "minimum",
    "maximum": "maximum",
    "where": "where",
}


def preprocess_qgis_raster_expr(
    expression: str, aliases: Sequence[str]
) -> tuple[str, dict[str, tuple[str, int]]]:
    """Translate QGIS rastercalc syntax into a safe Python expression for AST
    parsing."""

    text = str(expression).strip()
    token_map: dict[str, tuple[str, int]] = {}
    rev_map: dict[tuple[str, int], str] = {}

    def _placeholder(alias: str, band: int) -> str:
        key = (alias, band)
        if key not in rev_map:
            ident = f"__rband_{len(rev_map)}__"
            rev_map[key] = ident
            token_map[ident] = key
        return rev_map[key]

    # Replace quoted "alias@1" and unquoted alias@1 tokens longest-first
    sorted_aliases = sorted({str(a) for a in aliases if a}, key=len, reverse=True)
    for alias in sorted_aliases:
        escaped = re.escape(alias)
        pattern = re.compile(rf'"{escaped}@(\d+)"|(?<![\w@]){escaped}@(\d+)')

        def _sub(match: re.Match[str], _alias: str = alias) -> str:
            band = int(match.group(1) or match.group(2))
            return _placeholder(_alias, band)

        text = pattern.sub(_sub, text)

    # Reject any remaining unmapped @ references
    if "@" in text:
        raise ValueError(f"Unmapped layer reference in expression: {text}")

    # Rewrite operators cleanly
    text = text.replace("<>", "!=")
    text = text.replace("^", "**")
    # Standalone '=' -> '==' (preserve <=, >=, !=, ==)
    text = re.sub(r"(?<![<>!=])=(?!=)", "==", text)
    # Logical keywords (case-insensitive word boundaries)
    text = re.sub(r"\bAND\b", " and ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bOR\b", " or ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bNOT\b", " not ", text, flags=re.IGNORECASE)
    return text.strip(), token_map


def evaluate_raster_ast(
    expression: str,
    env_arrays: Mapping[str, Any],
    aliases: Sequence[str],
    *,
    token_map: dict[str, tuple[str, int]] | None = None,
    preprocessed: str | None = None,
) -> Any:
    """Safely evaluate a QGIS rastercalc expression over NumPy arrays."""

    import numpy as np

    if preprocessed is None or token_map is None:
        preprocessed, token_map = preprocess_qgis_raster_expr(expression, aliases)

    tree = ast.parse(preprocessed, mode="eval")
    resolved_vars = {}
    for ident, (alias, band) in token_map.items():
        if band != 1:
            raise ValueError("Fast AST raster evaluator currently supports band 1 only")
        resolved_vars[ident] = env_arrays[alias]

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, bool)):
                return (
                    float(node.value)
                    if not isinstance(node.value, bool)
                    else bool(node.value)
                )
            raise ValueError(f"Unsupported constant: {node.value!r}")
        if isinstance(node, ast.Name):
            if node.id in resolved_vars:
                return resolved_vars[node.id]
            lower = node.id.lower()
            if lower == "pi":
                return math.pi
            if lower == "e":
                return math.e
            raise ValueError(f"Unknown variable: {node.id}")
        if isinstance(node, ast.UnaryOp):
            operand = _eval(node.operand)
            if isinstance(node.op, ast.UAdd):
                return operand
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.Not):
                return np.logical_not(operand)
            raise ValueError(f"Unsupported unary op: {type(node.op).__name__}")
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                with np.errstate(divide="ignore", invalid="ignore"):
                    return left / right
            if isinstance(node.op, ast.Pow):
                with np.errstate(over="ignore", invalid="ignore"):
                    return np.power(left, right)
            if isinstance(node.op, ast.Mod):
                return np.mod(left, right)
            raise ValueError(f"Unsupported binary op: {type(node.op).__name__}")
        if isinstance(node, ast.BoolOp):
            vals = [_eval(v) for v in node.values]
            acc = vals[0]
            if isinstance(node.op, ast.And):
                for nxt in vals[1:]:
                    acc = np.logical_and(acc, nxt)
                return acc
            if isinstance(node.op, ast.Or):
                for nxt in vals[1:]:
                    acc = np.logical_or(acc, nxt)
                return acc
            raise ValueError(f"Unsupported bool op: {type(node.op).__name__}")
        if isinstance(node, ast.Compare):
            left = _eval(node.left)
            acc = None
            cur_left = left
            for op, comp in zip(node.ops, node.comparators):
                right = _eval(comp)
                if isinstance(op, ast.Eq):
                    cond = cur_left == right
                elif isinstance(op, ast.NotEq):
                    cond = cur_left != right
                elif isinstance(op, ast.Lt):
                    cond = cur_left < right
                elif isinstance(op, ast.LtE):
                    cond = cur_left <= right
                elif isinstance(op, ast.Gt):
                    cond = cur_left > right
                elif isinstance(op, ast.GtE):
                    cond = cur_left >= right
                else:
                    raise ValueError(f"Unsupported comparison: {type(op).__name__}")
                acc = cond if acc is None else np.logical_and(acc, cond)
                cur_left = right
            return acc
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.keywords:
                raise ValueError("Unsupported function call syntax")
            fname = node.func.id.lower()
            np_attr = _SAFE_CALLS.get(fname)
            if np_attr is None:
                raise ValueError(f"Unsupported function: {fname}")
            fn = getattr(np, np_attr)
            # NumPy ufuncs accept a positional output array. Raster expressions
            # must never write into a band supplied as an extra argument.
            if isinstance(fn, np.ufunc) and len(node.args) != fn.nin:
                raise ValueError(f"{fname} requires {fn.nin} input(s)")
            if np_attr == "where" and len(node.args) != 3:
                raise ValueError("where requires a condition and two branches")
            if np_attr == "round" and len(node.args) not in (1, 2):
                raise ValueError("round requires a value and optional precision")
            args = [_eval(arg) for arg in node.args]
            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                return fn(*args)
        raise ValueError(f"Unsupported AST syntax: {type(node).__name__}")

    try:
        result = _eval(tree)
    finally:
        resolved_vars.clear()  # The recursive closure can outlive this block.
    return np.asarray(result, dtype=np.float32)
