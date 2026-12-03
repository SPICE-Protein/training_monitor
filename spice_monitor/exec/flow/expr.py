# SPDX-License-Identifier: AGPL-3.0-or-later

"""Condition expressions without `eval`.

`ctx.next_step < ctx.max_steps and ctx.failures == 0` is parsed with `ast` and walked with
a whitelist: names, comparisons, boolean and arithmetic operators, attribute
and subscript access, and a few pure builtins. Anything else raises
`ValueError`, so a graph cannot smuggle arbitrary code through a condition.
"""
from __future__ import annotations

import ast
import operator

_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.FloorDiv: operator.floordiv,
}
_CMPOPS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
    ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}
_FUNCS = {
    "abs": abs, "min": min, "max": max, "len": len, "sum": sum,
    "round": round, "str": str, "int": int, "float": float, "bool": bool,
    "any": any, "all": all,
}


class EvalError(ValueError):
    pass


def _lookup(node, ctx):
    if isinstance(node, ast.Name):
        if node.id == "ctx":
            return ctx
        if node.id in ("True", "False", "None"):
            return {"True": True, "False": False, "None": None}[node.id]
        raise EvalError(f"unknown name {node.id!r}")
    if isinstance(node, ast.Attribute):
        base = _lookup(node.value, ctx)
        return _member(base, node.attr)
    if isinstance(node, ast.Subscript):
        base = _lookup(node.value, ctx)
        key = _eval(node.slice, ctx)
        return _member(base, key)
    raise EvalError("only ctx.attr and ctx[...] may name values")


def _member(base, key):
    if isinstance(base, dict):
        return base.get(key)
    if isinstance(base, (list, tuple)) and isinstance(key, int):
        return base[key] if -len(base) <= key < len(base) else None
    # No getattr: a condition never needs to walk Python internals, and
    # refusing here keeps `ctx.x.__class__` from reaching types at all.
    raise EvalError(f"cannot read {key!r} from {type(base).__name__}")


def _eval(node, ctx):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return _lookup(node, ctx)
    if isinstance(node, (ast.Attribute, ast.Subscript)):
        return _lookup(node, ctx)
    if isinstance(node, ast.BoolOp):
        values = [_eval(v, ctx) for v in node.values]
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, ctx)
        if isinstance(node.op, ast.Not):
            return not v
        if isinstance(node.op, ast.USub):
            return -v
        if isinstance(node.op, ast.UAdd):
            return +v
        raise EvalError("unsupported unary operator")
    if isinstance(node, ast.BinOp):
        fn = _BINOPS.get(type(node.op))
        if fn is None:
            raise EvalError("unsupported operator")
        return fn(_eval(node.left, ctx), _eval(node.right, ctx))
    if isinstance(node, ast.Compare):
        left = _eval(node.left, ctx)
        for op, comparator in zip(node.ops, node.comparators):
            fn = _CMPOPS.get(type(op))
            if fn is None:
                raise EvalError("unsupported comparison")
            right = _eval(comparator, ctx)
            if not fn(left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body, ctx) if _eval(node.test, ctx) else _eval(node.orelse, ctx)
    if isinstance(node, (ast.Tuple, ast.List)):
        return [_eval(e, ctx) for e in node.elts]
    if isinstance(node, ast.Dict):
        return {_eval(k, ctx): _eval(v, ctx) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS:
            raise EvalError("only whitelisted functions may be called")
        if node.keywords:
            raise EvalError("keyword arguments are not supported")
        return _FUNCS[node.func.id](*[_eval(a, ctx) for a in node.args])
    raise EvalError(f"unsupported syntax {type(node).__name__}")


def evaluate(expr: str, ctx: dict):
    if not expr or not expr.strip():
        raise EvalError("empty expression")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise EvalError(f"syntax error: {exc.msg}") from exc
    return _eval(tree.body, ctx)


def evaluate_bool(expr: str, ctx: dict) -> bool:
    return bool(evaluate(expr, ctx))