# SPDX-License-Identifier: AGPL-3.0-or-later

"""Run a user's Lua decision function in a small sandbox.

lupa gives us Lua 5.4 in process. Before the script loads, the dangerous
libraries are removed (`os`, `io`, `package`, `debug`, `load*`, `require`),
so a script cannot touch the filesystem, spawn processes or load C modules.
A debug hook counts VM instructions and raises once the budget is spent,
which stops infinite loops. `ctx` is rebuilt as plain Lua tables; no Python
object is handed across, so the script cannot reach the interpreter.

This is best-effort isolation for scripts written by the people who run the
monitor. It is not a hostile-code sandbox.
"""
from __future__ import annotations

try:  # optional dependency: the rest of the monitor works without it
    from lupa import LuaError, LuaRuntime
except Exception:  # noqa: BLE001 - import failure is reported at call time
    LuaError = Exception  # type: ignore[assignment]
    LuaRuntime = None  # type: ignore[assignment]

# 2000 hook ticks; the hook fires every 10k VM instructions, so a script can
# run about 20 million instructions before it is stopped.
HOOK_TICKS = 2000
HOOK_INTERVAL = 10_000

_GUARD = f"""
local __ticks = 0
local __limit = {HOOK_TICKS}
debug.sethook(function()
  __ticks = __ticks + 1
  if __ticks > __limit then
    error("lua instruction budget exceeded", 0)
  end
end, "", {HOOK_INTERVAL})
"""

_STRIP = """
os = nil; io = nil; package = nil; debug = nil
load = nil; loadstring = nil; loadfile = nil; dofile = nil; require = nil
module = nil; rawset = rawset; rawget = rawget
"""


def available() -> bool:
    return LuaRuntime is not None


def _to_lua(value):
    if isinstance(value, dict):
        return {str(k): _to_lua(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_lua(v) for v in value]
    return value


def _from_lua(value, depth: int = 0):
    if depth > 20:
        return None
    if isinstance(value, dict) or (
            hasattr(value, "items") and not isinstance(value, (list, tuple))):
        return {str(k): _from_lua(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_from_lua(v, depth + 1) for v in value]
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


def run(code: str, ctx: dict) -> dict:
    """Execute `code`, which must define `main(ctx)`, and return its table."""
    if LuaRuntime is None:
        raise RuntimeError("lupa is not installed; pip install lupa to run Lua nodes")
    if not code or "function main" not in code:
        raise ValueError("Lua node must define `function main(ctx)`")
    lua = LuaRuntime(unpack_returned_tuples=True)
    globals_ = lua.globals()
    globals_["ctx"] = _to_lua(ctx)
    try:
        lua.execute(_GUARD)
        lua.execute(_STRIP)
        lua.execute(code)
        result = globals_["main"](globals_["ctx"])
        return _from_lua(result) or {}
    except LuaError as exc:
        raise ValueError(f"lua: {exc}") from exc